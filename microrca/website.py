"""Website health checks: probe a URL and report what is wrong with it.

A check performs a real HTTP(S) GET (following redirects) and returns a
structured report: final status, redirect chain, DNS / connect / TLS /
time-to-first-byte / total timings, response size (capped), content
type, page title, an optional expected-text check, TLS certificate
expiry for HTTPS, and a list of findings with severities (site down,
5xx, 4xx, slow responses, redirect loops, missing title, missing
expected text, expiring certificates, mixed content).

Safety model (this code fetches caller-supplied URLs, so it is an SSRF
surface by design and is built accordingly):

- Only ``http`` and ``https`` URLs are accepted. URLs containing
  credentials (``user:pass@host``) are rejected outright.
- The hostname is resolved first and *every* resolved address is
  validated. If any address is not a globally routable IP (private,
  loopback, link-local, reserved, multicast, CGNAT, documentation
  ranges, and so on), the target is blocked. ``allow_private=True``
  disables this for local testing only; the HTTP API never sets it.
- The TCP connection is then made to one of those validated addresses
  directly, not by re-resolving the hostname. For HTTPS the TLS
  handshake still uses the original hostname for SNI and certificate
  verification, so pinning the address does not weaken TLS. This
  removes the usual DNS-rebinding time-of-check/time-of-use gap for
  the connection itself: the address that was validated is the address
  that is connected to. Each redirect hop is resolved, validated and
  pinned the same way.
- Residual limits, stated plainly: DNS answers are trusted at
  resolution time (a hostile resolver can still point a public name at
  a different *public* address; TLS certificate verification is the
  control for HTTPS, and plain HTTP has no such control). There is no
  HTTP proxy support, so checks always connect directly. Response
  bodies are capped, headers are capped, redirects are capped, and a
  single overall deadline bounds the whole check.
- If TLS certificate verification fails, one additional handshake is
  made with verification disabled *only to read the certificate dates*
  so an expired certificate can be reported as expired. No HTTP
  request is sent on that connection and no content from it is used.

The probe result maps onto the four diagnosis signals via
:func:`website_signals`, and :func:`diagnose_website` runs a check
alongside backend service metrics so a failing website (the symptom)
can be separated from a failing backend service (a likely cause).
"""

from __future__ import annotations

import html
import ipaddress
import math
import re
import socket
import ssl
import zlib
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlsplit

from .errors import BlockedTargetError, ValidationError

__all__ = ["check_website", "website_signals", "diagnose_website",
           "DEFAULT_TIMEOUT", "DEFAULT_MAX_REDIRECTS",
           "DEFAULT_MAX_BODY_BYTES"]

DEFAULT_TIMEOUT = 10.0
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_BODY_BYTES = 524_288
DEFAULT_SLOW_TTFB_MS = 1_000.0
DEFAULT_SLOW_TOTAL_MS = 3_000.0
_CERT_WARN_DAYS = 30
_CERT_ERROR_DAYS = 7
_MAX_URL_LENGTH = 2_048
_MAX_EXPECT_TEXT_LENGTH = 500
_MAX_HEADER_BYTES = 65_536
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
# Names that must never be fetched even if DNS resolves them to a
# public address (cloud metadata endpoints and local names).
_BLOCKED_HOSTNAMES = frozenset({
    "localhost", "metadata.google.internal", "metadata.goog",
})
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title\s*>",
                       re.IGNORECASE | re.DOTALL)
_MIXED_CONTENT_RE = re.compile(
    r"""(?:src|href|action)\s*=\s*["']http://""", re.IGNORECASE)
_USER_AGENT = "MicroRCA-website-check/1.0 (+health probe; stdlib)"


# ----------------------------------------------------------------------
# Input validation
# ----------------------------------------------------------------------

def _validate_options(expect_text: Any, timeout: Any,
                      max_redirects: Any, max_body_bytes: Any,
                      slow_ttfb_ms: Any, slow_total_ms: Any) -> None:
    if expect_text is not None:
        if not isinstance(expect_text, str) or not expect_text:
            raise ValidationError("expect_text must be a non-empty string")
        if len(expect_text) > _MAX_EXPECT_TEXT_LENGTH:
            raise ValidationError(
                f"expect_text exceeds {_MAX_EXPECT_TEXT_LENGTH} characters")
    if (not isinstance(timeout, (int, float))
            or isinstance(timeout, bool) or not math.isfinite(timeout)
            or not 0.1 <= timeout <= 60):
        raise ValidationError("timeout must be a number between 0.1 and 60")
    if (not isinstance(max_redirects, int)
            or isinstance(max_redirects, bool)
            or not 0 <= max_redirects <= 10):
        raise ValidationError("max_redirects must be an integer 0-10")
    if (not isinstance(max_body_bytes, int)
            or isinstance(max_body_bytes, bool)
            or not 1_024 <= max_body_bytes <= 5_000_000):
        raise ValidationError(
            "max_body_bytes must be an integer 1024-5000000")
    for name, value in (("slow_ttfb_ms", slow_ttfb_ms),
                        ("slow_total_ms", slow_total_ms)):
        if (not isinstance(value, (int, float))
                or isinstance(value, bool) or not math.isfinite(value)
                or value <= 0):
            raise ValidationError(f"{name} must be a positive number")


class _Target:
    """A validated URL, ready to resolve and connect to."""

    def __init__(self, url: str) -> None:
        if not isinstance(url, str) or not url.strip():
            raise ValidationError("url must be a non-empty string")
        url = url.strip()
        if len(url) > _MAX_URL_LENGTH:
            raise ValidationError(
                f"url exceeds {_MAX_URL_LENGTH} characters")
        if any(ord(c) < 33 or ord(c) == 127 for c in url):
            raise ValidationError("url must not contain whitespace or "
                                  "control characters")
        try:
            parts = urlsplit(url)
        except ValueError as exc:
            raise ValidationError(f"invalid url: {exc}") from None
        self.scheme = parts.scheme.lower()
        if self.scheme not in ("http", "https"):
            raise ValidationError(
                f"only http and https urls are supported, "
                f"got scheme {parts.scheme!r}")
        if parts.username or parts.password:
            raise ValidationError(
                "urls containing credentials are not accepted")
        host = parts.hostname
        if not host:
            raise ValidationError("url must contain a host")
        if "%" in host:
            raise ValidationError("percent-encoded hosts are not accepted")
        try:
            port = parts.port
        except ValueError:
            raise ValidationError("url port is invalid") from None
        self.port = port or (443 if self.scheme == "https" else 80)
        if not 1 <= self.port <= 65_535:
            raise ValidationError("url port is out of range")
        self.host = host.rstrip(".").lower()
        self.is_ip_literal = True
        try:
            ipaddress.ip_address(self.host)
        except ValueError:
            self.is_ip_literal = False
        if not self.is_ip_literal:
            try:
                self.host_ascii = self.host.encode("idna").decode("ascii")
            except (UnicodeError, ValueError):
                raise ValidationError(
                    f"invalid hostname: {host!r}") from None
        else:
            self.host_ascii = self.host
        self.path = parts.path or "/"
        if parts.query:
            self.path = f"{self.path}?{parts.query}"
        # Normalised URL for reporting and loop detection (no fragment).
        netloc = self.host_ascii
        if ":" in netloc:  # IPv6 literal
            netloc = f"[{netloc}]"
        default_port = 443 if self.scheme == "https" else 80
        if self.port != default_port:
            netloc = f"{netloc}:{self.port}"
        self.url = f"{self.scheme}://{netloc}{self.path}"
        self.host_header = netloc

    def check_hostname_allowed(self, allow_private: bool) -> None:
        if allow_private or self.is_ip_literal:
            return
        if (self.host in _BLOCKED_HOSTNAMES
                or self.host.endswith(_BLOCKED_SUFFIXES)):
            raise BlockedTargetError(
                f"host {self.host!r} is blocked: local and cloud "
                "metadata names are never fetched")


def _is_blocked_ip(ip_text: str) -> bool:
    """True unless the address is globally routable.

    ``is_global`` is False for private, loopback, link-local,
    reserved, multicast, unspecified, CGNAT and documentation ranges,
    which is exactly the SSRF blocklist needed here.
    """
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return True
    # Note: multicast addresses report is_global=True, so they (and
    # reserved/unspecified, belt and braces) are named explicitly.
    return (not addr.is_global or addr.is_multicast
            or addr.is_reserved or addr.is_unspecified)


def _resolve(target: _Target, allow_private: bool,
             deadline: float) -> tuple[list[str], float]:
    """Resolve and validate all addresses; return (ips, dns_ms)."""
    target.check_hostname_allowed(allow_private)
    if target.is_ip_literal:
        ips = [target.host]
        dns_ms = 0.0
    else:
        started = time.perf_counter()
        try:
            infos = socket.getaddrinfo(target.host_ascii, target.port,
                                       proto=socket.IPPROTO_TCP)
        except (socket.gaierror, UnicodeError) as exc:
            raise _ProbeFailure(
                "dns_failure",
                f"DNS resolution failed for {target.host}: {exc}",
            ) from None
        dns_ms = (time.perf_counter() - started) * 1000
        ips = []
        for info in infos:
            ip = str(info[4][0])
            if ip not in ips:
                ips.append(ip)
        if not ips:
            raise _ProbeFailure(
                "dns_failure",
                f"DNS resolution returned no addresses for {target.host}")
    if not allow_private:
        blocked = [ip for ip in ips if _is_blocked_ip(ip)]
        if blocked:
            raise BlockedTargetError(
                f"{target.host} resolves to non-public address(es) "
                f"{', '.join(blocked)}; private, loopback, link-local "
                "and reserved targets are blocked (pass allow_private "
                "for local testing only)")
    if time.monotonic() > deadline:
        raise _ProbeFailure("timeout", "timed out during DNS resolution")
    return ips, dns_ms


# ----------------------------------------------------------------------
# Minimal HTTP/1.1 client over a pinned, validated address
# ----------------------------------------------------------------------

class _ProbeFailure(Exception):
    """The site could not be probed; becomes a finding, not an error."""

    def __init__(self, code: str, message: str,
                 tls_info: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.tls_info = tls_info


class _Reader:
    """Buffered socket reader that records time to first byte."""

    def __init__(self, sock: socket.socket, deadline: float,
                 sent_at: float) -> None:
        self.sock = sock
        self.deadline = deadline
        self.sent_at = sent_at
        self.buffer = b""
        self.ttfb_ms: float | None = None

    def _fill(self) -> bool:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise _ProbeFailure("timeout", "timed out waiting for the "
                                           "response")
        self.sock.settimeout(remaining)
        try:
            chunk = self.sock.recv(65_536)
        except (socket.timeout, TimeoutError):
            raise _ProbeFailure(
                "timeout", "timed out waiting for the response") from None
        except (ConnectionResetError, ssl.SSLError, OSError) as exc:
            raise _ProbeFailure(
                "connection_failed",
                f"connection failed while reading: {exc}") from None
        if chunk and self.ttfb_ms is None:
            self.ttfb_ms = (time.perf_counter() - self.sent_at) * 1000
        self.buffer += chunk
        return bool(chunk)

    def read_until(self, marker: bytes, limit: int) -> bytes:
        while marker not in self.buffer:
            if len(self.buffer) > limit:
                raise _ProbeFailure(
                    "invalid_response",
                    "response headers exceeded the size limit")
            if not self._fill():
                raise _ProbeFailure(
                    "connection_failed",
                    "connection closed before a complete response")
        head, self.buffer = self.buffer.split(marker, 1)
        return head

    def read_line(self, limit: int = 8_192) -> bytes:
        return self.read_until(b"\r\n", limit)

    def read_exact(self, count: int) -> bytes:
        while len(self.buffer) < count:
            if not self._fill():
                break
        data, self.buffer = self.buffer[:count], self.buffer[count:]
        return data

    def read_up_to(self, count: int) -> bytes:
        """Read at most ``count`` bytes (fewer at end of stream)."""
        while len(self.buffer) < count:
            if not self._fill():
                break
        data, self.buffer = self.buffer[:count], self.buffer[count:]
        return data



def _connect(target: _Target, ips: list[str], deadline: float,
             ) -> tuple[socket.socket, float, float | None, dict | None]:
    """Connect to a validated IP; wrap TLS with the real hostname.

    Returns (socket, connect_ms, tls_ms, tls_info). ``tls_ms`` and
    ``tls_info`` are None for plain HTTP.
    """
    last_error: Exception | None = None
    for ip in ips:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _ProbeFailure("timeout", "timed out connecting")
        family = (socket.AF_INET6 if ":" in ip else socket.AF_INET)
        raw = socket.socket(family, socket.SOCK_STREAM)
        raw.settimeout(remaining)
        started = time.perf_counter()
        try:
            raw.connect((ip, target.port))
        except (socket.timeout, TimeoutError):
            raw.close()
            raise _ProbeFailure(
                "timeout",
                f"connection to {target.host}:{target.port} timed out",
            ) from None
        except OSError as exc:
            raw.close()
            last_error = exc
            continue
        connect_ms = (time.perf_counter() - started) * 1000
        if target.scheme != "https":
            return raw, connect_ms, None, None
        context = ssl.create_default_context()
        tls_started = time.perf_counter()
        try:
            raw.settimeout(max(0.01, deadline - time.monotonic()))
            wrapped = context.wrap_socket(
                raw, server_hostname=target.host_ascii)
        except ssl.SSLCertVerificationError as exc:
            raw.close()
            tls_info = _cert_only_probe(target, ip, deadline)
            raise _ProbeFailure(
                "tls_certificate_invalid",
                f"TLS certificate verification failed for "
                f"{target.host}: {exc.verify_message or exc}",
                tls_info=tls_info) from None
        except (socket.timeout, TimeoutError):
            raw.close()
            raise _ProbeFailure(
                "timeout", "timed out during the TLS handshake") from None
        except (ssl.SSLError, OSError) as exc:
            raw.close()
            raise _ProbeFailure(
                "tls_error",
                f"TLS handshake failed for {target.host}: {exc}",
            ) from None
        tls_ms = (time.perf_counter() - tls_started) * 1000
        return wrapped, connect_ms, tls_ms, _tls_info(wrapped)
    raise _ProbeFailure(
        "connection_failed",
        f"could not connect to {target.host}:{target.port}: {last_error}")


def _tls_info(sock: ssl.SSLSocket) -> dict:
    info: dict[str, Any] = {"version": sock.version(),
                            "cert_expires_at": None,
                            "cert_days_remaining": None}
    try:
        cert = sock.getpeercert()
    except (ValueError, ssl.SSLError):
        cert = {}
    not_after = cert.get("notAfter") if cert else None
    if not_after:
        try:
            expires = ssl.cert_time_to_seconds(not_after)
        except (ValueError, OverflowError):
            expires = None
        if expires is not None:
            info["cert_expires_at"] = datetime.fromtimestamp(
                expires, tz=timezone.utc).isoformat()
            info["cert_days_remaining"] = math.floor(
                (expires - time.time()) / 86_400)
    return info


def _cert_only_probe(target: _Target, ip: str,
                     deadline: float) -> dict | None:
    """Read certificate dates after a verification failure.

    Verification is disabled for this handshake only, no HTTP request
    is sent and nothing from the connection is trusted; the dates let
    the report distinguish an expired certificate from other failures.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    raw = socket.socket(family, socket.SOCK_STREAM)
    raw.settimeout(remaining)
    try:
        raw.connect((ip, target.port))
        wrapped = context.wrap_socket(
            raw, server_hostname=target.host_ascii)
        try:
            der = wrapped.getpeercert(binary_form=True)
        finally:
            wrapped.close()
    except (OSError, ssl.SSLError):
        raw.close()
        return None
    if not der:
        return None
    expires = _der_cert_not_after(der)
    if expires is None:
        return None
    return {"version": None,
            "cert_expires_at": datetime.fromtimestamp(
                expires, tz=timezone.utc).isoformat(),
            "cert_days_remaining": math.floor(
                (expires - time.time()) / 86_400)}


def _der_read_tlv(data: bytes, offset: int) -> tuple[int, int, int]:
    """Read one DER TLV header; return (tag, content_start, end)."""
    if offset + 2 > len(data):
        raise ValueError("truncated DER")
    tag = data[offset]
    offset += 1
    if tag & 0x1F == 0x1F:  # multi-byte tag, not expected here
        raise ValueError("unsupported DER tag")
    first = data[offset]
    offset += 1
    if first & 0x80:
        count = first & 0x7F
        if count == 0 or count > 4 or offset + count > len(data):
            raise ValueError("invalid DER length")
        length = int.from_bytes(data[offset:offset + count], "big")
        offset += count
    else:
        length = first
    end = offset + length
    if end > len(data):
        raise ValueError("truncated DER value")
    return tag, offset, end


def _der_cert_not_after(der: bytes) -> float | None:
    """Extract notAfter (epoch seconds) from a DER certificate.

    Certificate ::= SEQUENCE { tbsCertificate, ... } and
    TBSCertificate ::= SEQUENCE { [0] version OPTIONAL, serialNumber,
    signature, issuer, validity SEQUENCE { notBefore, notAfter }, ... }
    Parsed directly so no private ssl APIs or temp files are needed.
    """
    try:
        _, cert_start, _ = _der_read_tlv(der, 0)
        _, tbs_start, _ = _der_read_tlv(der, cert_start)
        offset = tbs_start
        tag, _, end = _der_read_tlv(der, offset)
        if tag == 0xA0:  # explicit version
            offset = end
        for _ in range(3):  # serialNumber, signature, issuer
            _, _, offset = _der_read_tlv(der, offset)
        _, validity_start, _ = _der_read_tlv(der, offset)
        _, _, offset = _der_read_tlv(der, validity_start)  # notBefore
        tag, start, end = _der_read_tlv(der, offset)  # notAfter
        text = der[start:end].decode("ascii")
    except (ValueError, UnicodeDecodeError, IndexError):
        return None
    try:
        if tag == 0x17:  # UTCTime YYMMDDHHMMSSZ
            parsed = datetime.strptime(text, "%y%m%d%H%M%SZ")
            # RFC 5280: years 50-99 are 19xx, 00-49 are 20xx.
            if parsed.year >= 2050:
                parsed = parsed.replace(year=parsed.year - 100)
        elif tag == 0x18:  # GeneralizedTime YYYYMMDDHHMMSSZ
            parsed = datetime.strptime(text, "%Y%m%d%H%M%SZ")
        else:
            return None
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc).timestamp()


def _read_body(reader: _Reader, status: int, headers: dict[str, str],
               max_body_bytes: int) -> tuple[bytes, bool]:
    """Read the body with a hard cap; return (body, truncated)."""
    if status in (204, 304) or 100 <= status < 200:
        return b"", False
    cap = max_body_bytes + 1  # one extra byte proves truncation
    transfer = headers.get("transfer-encoding", "").lower()
    if "chunked" in transfer:
        body = bytearray()
        while len(body) < cap:
            size_line = reader.read_line().strip().split(b";")[0]
            try:
                size = int(size_line, 16)
            except ValueError:
                raise _ProbeFailure(
                    "invalid_response",
                    "malformed chunked transfer encoding") from None
            if size == 0:
                # Consume trailers up to the blank line, bounded.
                for _ in range(100):
                    if reader.read_line() == b"":
                        break
                break
            want = min(size, cap - len(body))
            chunk = reader.read_exact(want)
            body += chunk
            if len(chunk) < want:
                break
            if want < size:
                break  # cap reached; no need to read further
            reader.read_exact(2)  # trailing CRLF after the chunk
        truncated = len(body) > max_body_bytes
        return bytes(body[:max_body_bytes]), truncated
    length_raw = headers.get("content-length")
    if length_raw is not None:
        try:
            length = int(length_raw)
        except ValueError:
            length = -1
        if length >= 0:
            body = reader.read_up_to(min(length, cap))
            return body[:max_body_bytes], length > max_body_bytes
    body = reader.read_up_to(cap)
    return body[:max_body_bytes], len(body) > max_body_bytes


def _maybe_decompress(body: bytes, content_encoding: str,
                      max_body_bytes: int) -> tuple[bytes, bool]:
    """Decompress a gzip/deflate body, capped like the raw read.

    The probe asks for ``Accept-Encoding: identity``, but some
    servers compress anyway; without this, title and expected-text
    checks would run on compressed bytes. Output is capped at
    ``max_body_bytes`` so a zip bomb cannot expand unboundedly.
    Undecodable bodies are returned unchanged.
    """
    encoding = content_encoding.lower()
    if not body or ("gzip" not in encoding and "deflate" not in encoding):
        return body, False
    wbits = 31 if "gzip" in encoding else zlib.MAX_WBITS
    try:
        decompressor = zlib.decompressobj(wbits)
        out = decompressor.decompress(body, max_body_bytes + 1)
    except zlib.error:
        return body, False
    truncated = len(out) > max_body_bytes or bool(
        decompressor.unconsumed_tail)
    return out[:max_body_bytes], truncated


def _fetch_once(target: _Target, allow_private: bool, deadline: float,
                max_body_bytes: int) -> dict:
    """One HTTP request (no redirect following) to a validated target."""
    ips, dns_ms = _resolve(target, allow_private, deadline)
    sock, connect_ms, tls_ms, tls_info = _connect(target, ips, deadline)
    try:
        request = (
            f"GET {target.path} HTTP/1.1\r\n"
            f"Host: {target.host_header}\r\n"
            f"User-Agent: {_USER_AGENT}\r\n"
            "Accept: text/html,application/xhtml+xml,*/*;q=0.8\r\n"
            "Accept-Encoding: identity\r\n"
            "Connection: close\r\n"
            "\r\n").encode("ascii", "replace")
        sent_at = time.perf_counter()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _ProbeFailure("timeout", "timed out before sending "
                                           "the request")
        sock.settimeout(remaining)
        try:
            sock.sendall(request)
        except (socket.timeout, TimeoutError):
            raise _ProbeFailure(
                "timeout", "timed out sending the request") from None
        except OSError as exc:
            raise _ProbeFailure(
                "connection_failed",
                f"failed sending the request: {exc}") from None
        reader = _Reader(sock, deadline, sent_at)
        head = reader.read_until(b"\r\n\r\n", _MAX_HEADER_BYTES)
        lines = head.decode("iso-8859-1").split("\r\n")
        match = re.match(r"HTTP/\d\.\d\s+(\d{3})(?:\s+(.*))?$", lines[0])
        if not match:
            raise _ProbeFailure(
                "invalid_response",
                f"unrecognised HTTP response: {lines[0][:80]!r}")
        status = int(match.group(1))
        reason = (match.group(2) or "").strip()
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers.setdefault(name.strip().lower(), value.strip())
        is_redirect = status in _REDIRECT_STATUSES and "location" in headers
        if is_redirect:
            body, truncated = b"", False
        else:
            body, truncated = _read_body(reader, status, headers,
                                         max_body_bytes)
            body, extra_truncated = _maybe_decompress(
                body, headers.get("content-encoding", ""),
                max_body_bytes)
            truncated = truncated or extra_truncated
        return {
            "status": status, "reason": reason, "headers": headers,
            "body": body, "truncated": truncated,
            "dns_ms": dns_ms, "connect_ms": connect_ms,
            "tls_ms": tls_ms, "tls_info": tls_info,
            "ttfb_ms": reader.ttfb_ms,
        }
    finally:
        try:
            sock.close()
        except OSError:
            pass


# ----------------------------------------------------------------------
# Findings
# ----------------------------------------------------------------------

def _finding(code: str, severity: str, message: str) -> dict:
    return {"code": code, "severity": severity, "message": message}


def _cert_findings(tls_info: dict | None) -> list[dict]:
    if not tls_info:
        return []
    days = tls_info.get("cert_days_remaining")
    if days is None:
        return []
    if days < 0:
        return [_finding(
            "cert_expired", "critical",
            f"TLS certificate expired {-days} day(s) ago "
            f"({tls_info.get('cert_expires_at')})")]
    if days <= _CERT_ERROR_DAYS:
        return [_finding(
            "cert_expiring_soon", "error",
            f"TLS certificate expires in {days} day(s) "
            f"({tls_info.get('cert_expires_at')})")]
    if days <= _CERT_WARN_DAYS:
        return [_finding(
            "cert_expiring_soon", "warning",
            f"TLS certificate expires in {days} day(s) "
            f"({tls_info.get('cert_expires_at')})")]
    return []


def _decode_body(body: bytes, content_type: str | None) -> str:
    charset = "utf-8"
    if content_type:
        match = re.search(r"charset=([\w.-]+)", content_type)
        if match:
            charset = match.group(1)
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _extract_title(text: str) -> str | None:
    match = _TITLE_RE.search(text)
    if not match:
        return None
    title = html.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
    return title[:200] or None


# ----------------------------------------------------------------------
# Public API
# ----------------------------------------------------------------------

def check_website(url: str, *, expect_text: str | None = None,
                  timeout: float = DEFAULT_TIMEOUT,
                  max_redirects: int = DEFAULT_MAX_REDIRECTS,
                  max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
                  allow_private: bool = False,
                  slow_ttfb_ms: float = DEFAULT_SLOW_TTFB_MS,
                  slow_total_ms: float = DEFAULT_SLOW_TOTAL_MS) -> dict:
    """Probe ``url`` and return a structured health report.

    Invalid input (non-http(s) scheme, credentials in the URL, bad
    options) raises :class:`~microrca.errors.ValidationError`; a
    target that resolves to a non-public address raises
    :class:`~microrca.errors.BlockedTargetError` unless
    ``allow_private`` is set (local testing only). A site that is
    down, slow or broken does not raise: it is reported in
    ``findings`` with ``ok`` set to False.

    ``ok`` is False when any finding has severity ``critical`` or
    ``error``. Warnings (slow response, missing title, mixed content,
    certificate expiring within 30 days) leave ``ok`` True.
    """
    _validate_options(expect_text, timeout, max_redirects,
                      max_body_bytes, slow_ttfb_ms, slow_total_ms)
    target = _Target(url)
    started = time.perf_counter()
    deadline = time.monotonic() + float(timeout)
    findings: list[dict] = []
    redirects: list[dict] = []
    visited = [target.url]
    result: dict | None = None
    error: str | None = None
    current = target

    while True:
        try:
            result = _fetch_once(current, allow_private, deadline,
                                 max_body_bytes)
        except BlockedTargetError:
            if not redirects:
                raise  # the caller's own target: an input error
            findings.append(_finding(
                "blocked_redirect", "critical",
                f"redirect to {current.url} was blocked: it resolves "
                "to a non-public address"))
            error = "redirect target blocked"
            break
        except _ProbeFailure as failure:
            severity = "critical"
            findings.append(_finding(failure.code, severity,
                                     failure.message))
            findings.extend(_cert_findings(failure.tls_info))
            error = failure.message
            result = {"status": None, "reason": "", "headers": {},
                      "body": b"", "truncated": False, "dns_ms": None,
                      "connect_ms": None, "tls_ms": None,
                      "tls_info": failure.tls_info, "ttfb_ms": None}
            break
        status = result["status"]
        location = result["headers"].get("location")
        if status not in _REDIRECT_STATUSES or not location:
            break
        next_url = urljoin(current.url, location)
        redirects.append({"url": current.url, "status": status,
                          "location": next_url})
        if len(redirects) > max_redirects:
            findings.append(_finding(
                "too_many_redirects", "error",
                f"more than {max_redirects} redirects"))
            break
        try:
            next_target = _Target(next_url)
        except ValidationError as exc:
            findings.append(_finding(
                "invalid_redirect", "error",
                f"redirect to an unusable URL {next_url!r}: {exc}"))
            break
        if next_target.url in visited:
            findings.append(_finding(
                "redirect_loop", "error",
                f"redirect loop: {next_target.url} was already visited"))
            current = next_target
            break
        if current.scheme == "https" and next_target.scheme == "http":
            findings.append(_finding(
                "insecure_redirect", "warning",
                "redirect downgrades https to http"))
        visited.append(next_target.url)
        current = next_target

    total_ms = (time.perf_counter() - started) * 1000
    assert result is not None
    status = result["status"]
    headers = result["headers"]
    body: bytes = result["body"]
    content_type = headers.get("content-type")
    content_length = None
    if headers.get("content-length"):
        try:
            content_length = int(headers["content-length"])
        except ValueError:
            content_length = None
    is_html = bool(content_type and "html" in content_type.lower())
    if not is_html and content_type is None and body:
        # Some servers omit Content-Type; sniff the obvious case.
        head = body[:512].lstrip().lower()
        is_html = head.startswith((b"<!doctype html", b"<html"))
    text = _decode_body(body, content_type) if body else ""
    title = _extract_title(text) if is_html else None

    if status is not None and not any(
            f["code"] in ("too_many_redirects", "redirect_loop",
                          "invalid_redirect", "blocked_redirect") for f in findings):
        if status >= 500:
            findings.append(_finding(
                "server_error", "critical",
                f"server returned {status} {result['reason']}".strip()))
        elif status >= 400:
            findings.append(_finding(
                "client_error", "error",
                f"server returned {status} {result['reason']}".strip()))
        elif status >= 300:
            findings.append(_finding(
                "unexpected_redirect", "warning",
                f"final response is a redirect status {status} with "
                "no usable Location header"))
        elif status < 200:
            findings.append(_finding(
                "unexpected_status", "error",
                f"final response status is {status}"))
    if status is not None and 200 <= status < 300 and is_html \
            and not body:
        findings.append(_finding(
            "empty_body", "warning",
            "page returned success with an empty body"))
    if is_html and 200 <= (status or 0) < 300 and title is None:
        findings.append(_finding(
            "missing_title", "warning",
            "HTML page has no <title> (or it is empty)"))
    expected_found: bool | None = None
    if expect_text is not None:
        expected_found = expect_text in text
        if not expected_found and status is not None:
            findings.append(_finding(
                "expected_text_missing", "error",
                f"expected text not found in the response body: "
                f"{expect_text[:80]!r}"))
    if current.scheme == "https" and is_html and text:
        mixed = _MIXED_CONTENT_RE.findall(text)
        if mixed:
            findings.append(_finding(
                "mixed_content", "warning",
                f"HTTPS page references {len(mixed)} http:// "
                "resource(s) in src/href/action attributes"))
    ttfb_ms = result["ttfb_ms"]
    if ttfb_ms is not None and ttfb_ms > slow_ttfb_ms:
        findings.append(_finding(
            "slow_ttfb", "warning",
            f"time to first byte {ttfb_ms:.0f} ms exceeds "
            f"{slow_ttfb_ms:.0f} ms"))
    if status is not None and total_ms > slow_total_ms:
        findings.append(_finding(
            "slow_total", "warning",
            f"total check time {total_ms:.0f} ms exceeds "
            f"{slow_total_ms:.0f} ms"))
    findings.extend(_cert_findings(result["tls_info"]))
    # De-duplicate certificate findings (failure path may add twice).
    seen_codes: set[str] = set()
    unique_findings = []
    for item in findings:
        if item["code"] in ("cert_expired", "cert_expiring_soon"):
            if item["code"] in seen_codes:
                continue
            seen_codes.add(item["code"])
        unique_findings.append(item)
    findings = unique_findings

    ok = not any(f["severity"] in ("critical", "error")
                  for f in findings)

    def _round(value: float | None) -> float | None:
        return None if value is None else round(value, 1)

    report = {
        "url": target.url,
        "final_url": current.url,
        "ok": ok,
        "status": status,
        "status_text": result["reason"] or None,
        "redirects": redirects,
        "redirect_count": len(redirects),
        "timings_ms": {
            "dns": _round(result["dns_ms"]),
            "connect": _round(result["connect_ms"]),
            "tls": _round(result["tls_ms"]),
            "ttfb": _round(ttfb_ms),
            "total": round(total_ms, 1),
        },
        "content_type": content_type,
        "content_length": content_length,
        "bytes_read": len(body),
        "body_truncated": result["truncated"],
        "title": title,
        "title_present": title is not None,
        "expected_text": (None if expect_text is None else {
            "text": expect_text, "found": bool(expected_found)}),
        "tls": result["tls_info"],
        "findings": findings,
        "error": error,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    report["signals"] = website_signals(report)
    return report


def website_signals(report: dict) -> dict[str, float]:
    """Map a health report onto the four diagnosis signals.

    A single probe is a symptom sample, not a metric window, so the
    mapping is deliberately coarse: a down or 5xx site is
    ``error_rate`` 1.0, a 4xx or missing expected text is 0.5, and a
    healthy site is 0.0. ``latency_p95_ms`` uses the probe's total
    time as a stand-in for page latency. ``log_burst_rate`` and
    ``saturation`` are 0.0 because a website probe observes neither;
    supply real backend values for those when diagnosing.
    """
    codes = {f["code"] for f in report.get("findings", [])}
    status = report.get("status")
    if status is None or (status is not None and status >= 500) \
            or codes & {"dns_failure", "connection_failed", "tls_error",
                        "tls_certificate_invalid", "timeout",
                        "blocked_redirect", "cert_expired"}:
        error_rate = 1.0
    elif (status is not None and status >= 400) \
            or "expected_text_missing" in codes \
            or codes & {"redirect_loop", "too_many_redirects"}:
        error_rate = 0.5
    else:
        error_rate = 0.0
    total = (report.get("timings_ms") or {}).get("total") or 0.0
    return {
        "error_rate": error_rate,
        "latency_p95_ms": float(total),
        "log_burst_rate": 0.0,
        "saturation": 0.0,
    }


# Baseline assumed for the website service when the caller supplies
# none: a healthy site errors ~never and answers in a few hundred ms.
_WEBSITE_BASELINE = {
    "error_rate": {"mean": 0.0, "std": 0.05},
    "latency_p95_ms": {"mean": 300.0, "std": 300.0},
    "log_burst_rate": {"mean": 0.0, "std": 1.0},
    "saturation": {"mean": 0.0, "std": 1.0},
}


def diagnose_website(url: str, *, expect_text: str | None = None,
                     timeout: float = DEFAULT_TIMEOUT,
                     max_redirects: int = DEFAULT_MAX_REDIRECTS,
                     max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
                     allow_private: bool = False,
                     service_name: str = "website",
                     log_lines: Any = None,
                     services_current: Any = None,
                     services_baseline: Any = None,
                     incident_id: Any = "WEBSITE-CHECK",
                     config: Any = None) -> dict:
    """Check a website and diagnose it alongside backend services.

    The probe becomes one extra service (``service_name``) in the
    existing four-signal diagnosis. If a backend service ranks above
    the website, the website failure is most likely a symptom of that
    backend cause; if the website itself ranks first and no backend
    service is anomalous, the problem is more likely at the edge
    (DNS, TLS, hosting, CDN or the frontend itself). Returns
    ``{"website": report, "diagnosis": ..., "interpretation": str}``.
    The existing :func:`microrca.diagnose` API is unchanged.
    """
    from .diagnose import diagnose  # deferred: avoids an import cycle

    report = check_website(
        url, expect_text=expect_text, timeout=timeout,
        max_redirects=max_redirects, max_body_bytes=max_body_bytes,
        allow_private=allow_private)
    current = dict(services_current or {})
    baseline = dict(services_baseline or {})
    name = service_name
    if name in current:
        name = f"{service_name}-probe"
    current[name] = report["signals"]
    baseline.setdefault(name, dict(_WEBSITE_BASELINE))
    diagnosis = diagnose(log_lines or [], current, baseline,
                         incident_id, config=config)
    root = diagnosis["root_cause"]
    if report["ok"] and not any(
            f["severity"] == "warning" for f in report["findings"]):
        interpretation = (
            "The website probe is healthy. If users still report "
            "problems, they are not visible from this probe (for "
            "example a specific page, region, browser or logged-in "
            "flow); check backend signals and logs.")
    elif root and root != name:
        interpretation = (
            f"The website is showing symptoms, but {root} ranks as "
            "the more likely root cause in the backend signals. "
            "Treat the website failure as a symptom and investigate "
            f"{root} first.")
    elif root == name:
        interpretation = (
            "The website probe itself is the most anomalous signal "
            "and no backend service explains it. Look at the edge "
            "first: DNS, TLS certificate, hosting/CDN, redirects and "
            "the frontend deployment, using the findings list.")
    else:
        interpretation = (
            "The website probe found problems, but no service ranked "
            "as a root cause. Use the findings list directly.")
    return {"website": report, "diagnosis": diagnosis,
            "interpretation": interpretation}
