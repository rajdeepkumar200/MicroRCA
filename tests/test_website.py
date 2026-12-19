#!/usr/bin/env python3
"""Website health-check tests.

A real stdlib HTTP server on an ephemeral loopback port serves the
test pages; checks against it use ``allow_private=True`` (the local
testing override). SSRF tests mock DNS resolution and assert that
private, loopback, link-local and metadata targets are blocked
before any connection is attempted. No external network is used.
"""

import http.client
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import gzip
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from microrca import check_website, diagnose_website, website_signals  # noqa: E402
from microrca.api import make_server  # noqa: E402
from microrca.cli import main as cli_main  # noqa: E402
from microrca.config import Config  # noqa: E402
from microrca.errors import BlockedTargetError, ValidationError  # noqa: E402
from microrca.website import _cert_findings, _is_blocked_ip  # noqa: E402

PAGE = (b"<html><head><title>Test Site</title></head>"
        b"<body>Hello MicroRCA</body></html>")


class _SiteHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, body, content_type="text/html; charset=utf-8",
              extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self._send(200, PAGE)
        elif self.path == "/missing":
            self._send(404, b"<html><head><title>Not Found</title>"
                            b"</head><body>nope</body></html>")
        elif self.path == "/broken":
            self._send(500, b"<html><head><title>Error</title></head>"
                            b"<body>boom</body></html>")
        elif self.path == "/old":
            self._send(301, b"", extra={"Location": "/"})
        elif self.path == "/loop":
            self._send(302, b"", extra={"Location": "/loop"})
        elif self.path == "/chain":
            self._send(302, b"", extra={"Location": "/chain2"})
        elif self.path == "/chain2":
            self._send(302, b"", extra={"Location": "/"})
        elif self.path == "/to-private":
            self._send(302, b"", extra={
                "Location": "http://169.254.169.254/latest/meta-data/"})
        elif self.path == "/slow":
            time.sleep(1.5)
            self._send(200, PAGE)
        elif self.path == "/no-title":
            self._send(200, b"<html><body>no title here</body></html>")
        elif self.path == "/mixed":
            self._send(200, b"<html><head><title>Mixed</title></head>"
                            b'<body><img src="http://cdn.example.com/a.png">'
                            b"</body></html>")
        elif self.path == "/big":
            self._send(200, b"<html><head><title>Big</title></head>"
                            b"<body>" + b"x" * 100_000 + b"</body></html>")
        elif self.path == "/json":
            self._send(200, b'{"status": "ok"}',
                       content_type="application/json")
        else:
            self._send(404, PAGE)


class WebsiteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _SiteHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def url(self, path="/"):
        return f"http://127.0.0.1:{self.port}{path}"

    def check(self, path="/", **kwargs):
        kwargs.setdefault("allow_private", True)
        kwargs.setdefault("timeout", 5)
        return check_website(self.url(path), **kwargs)

    @staticmethod
    def codes(report):
        return {f["code"] for f in report["findings"]}


class TestProbe(WebsiteTestCase):
    def test_healthy_page(self):
        report = self.check("/", expect_text="Hello MicroRCA")
        self.assertTrue(report["ok"])
        self.assertEqual(report["status"], 200)
        self.assertEqual(report["title"], "Test Site")
        self.assertTrue(report["title_present"])
        self.assertEqual(report["expected_text"],
                         {"text": "Hello MicroRCA", "found": True})
        self.assertIn("text/html", report["content_type"])
        self.assertEqual(report["bytes_read"], len(PAGE))
        self.assertFalse(report["body_truncated"])
        self.assertEqual(report["findings"], [])
        for key in ("dns", "connect", "ttfb", "total"):
            self.assertIsNotNone(report["timings_ms"][key], key)
        self.assertIsNone(report["timings_ms"]["tls"])
        self.assertIsNone(report["tls"])
        json.dumps(report)  # report must be JSON-serialisable

    def test_404_is_client_error(self):
        report = self.check("/missing")
        self.assertFalse(report["ok"])
        self.assertEqual(report["status"], 404)
        self.assertIn("client_error", self.codes(report))

    def test_500_is_server_error(self):
        report = self.check("/broken")
        self.assertFalse(report["ok"])
        self.assertIn("server_error", self.codes(report))
        self.assertEqual(report["signals"]["error_rate"], 1.0)

    def test_redirect_followed_and_recorded(self):
        report = self.check("/old")
        self.assertTrue(report["ok"])
        self.assertEqual(report["status"], 200)
        self.assertEqual(report["redirect_count"], 1)
        self.assertEqual(report["redirects"][0]["status"], 301)
        self.assertTrue(report["final_url"].endswith(f":{self.port}/"))

    def test_redirect_loop_detected(self):
        report = self.check("/loop")
        self.assertFalse(report["ok"])
        self.assertIn("redirect_loop", self.codes(report))

    def test_too_many_redirects(self):
        report = self.check("/chain", max_redirects=1)
        self.assertFalse(report["ok"])
        self.assertIn("too_many_redirects", self.codes(report))

    def test_slow_response_warns_but_ok(self):
        report = self.check("/slow", slow_ttfb_ms=100,
                            slow_total_ms=100)
        self.assertEqual(report["status"], 200)
        self.assertIn("slow_ttfb", self.codes(report))
        self.assertIn("slow_total", self.codes(report))
        self.assertTrue(report["ok"])  # warnings do not fail the check

    def test_timeout_is_down_finding(self):
        report = self.check("/slow", timeout=0.3)
        self.assertFalse(report["ok"])
        self.assertIsNone(report["status"])
        self.assertIn("timeout", self.codes(report))

    def test_connection_refused_is_down(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()
        report = check_website(f"http://127.0.0.1:{dead_port}/",
                               allow_private=True, timeout=3)
        self.assertFalse(report["ok"])
        self.assertIn("connection_failed", self.codes(report))
        self.assertEqual(report["signals"]["error_rate"], 1.0)

    def test_expected_text_missing(self):
        report = self.check("/", expect_text="not on the page")
        self.assertFalse(report["ok"])
        self.assertIn("expected_text_missing", self.codes(report))
        self.assertFalse(report["expected_text"]["found"])

    def test_missing_title_warns(self):
        report = self.check("/no-title")
        self.assertIn("missing_title", self.codes(report))
        self.assertFalse(report["title_present"])
        self.assertTrue(report["ok"])

    def test_json_page_needs_no_title(self):
        report = self.check("/json")
        self.assertTrue(report["ok"])
        self.assertNotIn("missing_title", self.codes(report))

    def test_body_cap_truncates(self):
        report = self.check("/big", max_body_bytes=2_048)
        self.assertEqual(report["bytes_read"], 2_048)
        self.assertTrue(report["body_truncated"])
        self.assertGreater(report["content_length"], 2_048)

    def test_mixed_content_needs_https(self):
        # The same page over plain HTTP is not mixed content; the
        # HTTPS case is covered by the finding logic test below.
        report = self.check("/mixed")
        self.assertNotIn("mixed_content", self.codes(report))


class TestRawResponses(unittest.TestCase):
    """Chunked transfer encoding and gzip bodies via a raw socket."""

    def serve_once(self, response: bytes) -> int:
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        def run():
            conn, _ = listener.accept()
            conn.recv(65_536)
            conn.sendall(response)
            conn.close()
            listener.close()

        threading.Thread(target=run, daemon=True).start()
        return port

    def test_chunked_body(self):
        chunk = PAGE
        response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
            + f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n"
            + b"0\r\n\r\n")
        port = self.serve_once(response)
        report = check_website(f"http://127.0.0.1:{port}/",
                               allow_private=True, timeout=5,
                               expect_text="Hello MicroRCA")
        self.assertTrue(report["ok"])
        self.assertEqual(report["title"], "Test Site")

    def test_gzip_body_decompressed(self):
        compressed = gzip.compress(PAGE)
        response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
            b"Content-Encoding: gzip\r\n"
            + f"Content-Length: {len(compressed)}\r\n\r\n".encode()
            + compressed)
        port = self.serve_once(response)
        report = check_website(f"http://127.0.0.1:{port}/",
                               allow_private=True, timeout=5,
                               expect_text="Hello MicroRCA")
        self.assertTrue(report["ok"])
        self.assertEqual(report["bytes_read"], len(PAGE))


class TestValidationAndSsrf(WebsiteTestCase):
    def test_invalid_urls_rejected(self):
        for bad in ("", "not a url", "ftp://example.com/",
                    "file:///etc/passwd", "http://", "https://:443/",
                    "http://example.com:99999/", "gopher://example.com/"):
            with self.assertRaises(ValidationError, msg=bad):
                check_website(bad)

    def test_credentials_rejected(self):
        with self.assertRaises(ValidationError):
            check_website("https://user:secret@example.com/")
        with self.assertRaises(ValidationError):
            check_website("http://user@example.com/")

    def test_bad_options_rejected(self):
        for kwargs in ({"timeout": 0}, {"timeout": 10_000},
                       {"max_redirects": -1}, {"max_redirects": 99},
                       {"max_body_bytes": 10}, {"expect_text": ""},
                       {"expect_text": 42}):
            with self.assertRaises(ValidationError, msg=str(kwargs)):
                check_website("https://example.com/", **kwargs)

    def test_loopback_blocked_by_default(self):
        with self.assertRaises(BlockedTargetError):
            check_website(self.url("/"), timeout=3)

    def test_private_and_metadata_ips_blocked(self):
        for ip in ("10.0.0.5", "172.16.1.1", "192.168.1.1", "127.0.0.1",
                   "169.254.169.254", "0.0.0.0", "::1", "fe80::1",
                   "100.64.0.1", "198.18.0.1", "224.0.0.1",
                   "192.0.2.1", "240.0.0.1"):
            self.assertTrue(_is_blocked_ip(ip), ip)
            with self.assertRaises(BlockedTargetError, msg=ip):
                host = f"[{ip}]" if ":" in ip else ip
                check_website(f"http://{host}/", timeout=2)
        self.assertFalse(_is_blocked_ip("93.184.216.34"))
        self.assertFalse(_is_blocked_ip("2606:2800:220:1:248:1893:25c8:1946"))

    def test_localhost_names_blocked(self):
        for url in ("http://localhost:8000/", "http://app.local/",
                    "http://metadata.google.internal/",
                    "http://db.internal/"):
            with self.assertRaises(BlockedTargetError, msg=url):
                check_website(url, timeout=2)

    def test_dns_resolving_to_private_blocked(self):
        fake = [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("10.1.2.3", 443))]
        with mock.patch("microrca.website.socket.getaddrinfo",
                        return_value=fake):
            with self.assertRaises(BlockedTargetError):
                check_website("https://public-name.example/", timeout=2)

    def test_dns_mixed_public_and_private_blocked(self):
        # One private address among public ones still blocks: the
        # connection must never be able to land on the private one.
        fake = [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("93.184.216.34", 80)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("127.0.0.1", 80))]
        with mock.patch("microrca.website.socket.getaddrinfo",
                        return_value=fake):
            with self.assertRaises(BlockedTargetError):
                check_website("http://mixed.example/", timeout=2)

    def test_dns_failure_is_finding_not_exception(self):
        with mock.patch("microrca.website.socket.getaddrinfo",
                        side_effect=socket.gaierror("no such host")):
            report = check_website("https://no-such-host.example/",
                                   timeout=2)
        self.assertFalse(report["ok"])
        self.assertIn("dns_failure", self.codes(report))

    def test_allow_private_override(self):
        report = self.check("/", allow_private=True)
        self.assertTrue(report["ok"])


class TestRedirectToPrivate(WebsiteTestCase):
    def test_redirect_to_metadata_address_blocked(self):
        # Serve the redirect from a public-looking name by mocking
        # DNS for the first hop only: the redirect target is an IP
        # literal and must be blocked by the IP check itself.
        real_getaddrinfo = socket.getaddrinfo

        def fake_dns(host, port, *args, **kwargs):
            if host == "site.example":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                         ("127.0.0.1", port))]
            return real_getaddrinfo(host, port, *args, **kwargs)

        # allow_private is needed for the loopback first hop, which
        # would also allow the redirect; instead patch the IP check
        # to treat only loopback as allowed for this test.
        import microrca.website as website
        real_blocked = website._is_blocked_ip

        def selective(ip):
            return False if ip == "127.0.0.1" else real_blocked(ip)

        with mock.patch("microrca.website.socket.getaddrinfo",
                        side_effect=fake_dns), \
                mock.patch.object(website, "_is_blocked_ip", selective):
            report = check_website(
                f"http://site.example:{self.port}/to-private",
                timeout=5)
        self.assertFalse(report["ok"])
        self.assertIn("blocked_redirect", self.codes(report))


@unittest.skipUnless(shutil.which("openssl"), "openssl not available")
class TestTlsCertificate(unittest.TestCase):
    """Self-signed local HTTPS: verification fails, dates still read."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cert = os.path.join(cls.tmp, "cert.pem")
        key = os.path.join(cls.tmp, "key.pem")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048",
             "-keyout", key, "-out", cert, "-days", "10", "-nodes",
             "-subj", "/CN=localhost",
             "-addext", "subjectAltName=IP:127.0.0.1"],
            check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _SiteHandler)
        cls.server.socket = context.wrap_socket(cls.server.socket,
                                                server_side=True)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_self_signed_cert_reported_with_expiry(self):
        report = check_website(f"https://127.0.0.1:{self.port}/",
                               allow_private=True, timeout=5)
        self.assertFalse(report["ok"])
        codes = {f["code"] for f in report["findings"]}
        self.assertIn("tls_certificate_invalid", codes)
        self.assertIsNotNone(report["tls"])
        self.assertIn(report["tls"]["cert_days_remaining"], (9, 10))
        self.assertIn("cert_expiring_soon", codes)


class TestFindingsLogic(unittest.TestCase):
    def test_cert_expiry_findings(self):
        expired = _cert_findings({"cert_days_remaining": -3,
                                  "cert_expires_at": "2026-01-01"})
        self.assertEqual(expired[0]["code"], "cert_expired")
        self.assertEqual(expired[0]["severity"], "critical")
        soon = _cert_findings({"cert_days_remaining": 5,
                               "cert_expires_at": "2026-01-01"})
        self.assertEqual(soon[0]["code"], "cert_expiring_soon")
        self.assertEqual(soon[0]["severity"], "error")
        warn = _cert_findings({"cert_days_remaining": 20,
                               "cert_expires_at": "2026-01-01"})
        self.assertEqual(warn[0]["severity"], "warning")
        self.assertEqual(_cert_findings(
            {"cert_days_remaining": 90,
             "cert_expires_at": "2026-01-01"}), [])
        self.assertEqual(_cert_findings(None), [])

    def test_mixed_content_detected_on_https(self):
        import microrca.website as website
        text = '<img src="http://cdn.example.com/a.png">'
        self.assertEqual(len(website._MIXED_CONTENT_RE.findall(text)), 1)
        self.assertEqual(website._MIXED_CONTENT_RE.findall(
            '<a href="https://example.com/">x</a>'), [])

    def test_signals_mapping(self):
        healthy = {"status": 200, "findings": [],
                   "timings_ms": {"total": 120.0}}
        self.assertEqual(website_signals(healthy)["error_rate"], 0.0)
        self.assertEqual(website_signals(healthy)["latency_p95_ms"], 120.0)
        not_found = {"status": 404,
                     "findings": [{"code": "client_error"}],
                     "timings_ms": {"total": 50.0}}
        self.assertEqual(website_signals(not_found)["error_rate"], 0.5)
        down = {"status": None,
                "findings": [{"code": "connection_failed"}],
                "timings_ms": {"total": 5.0}}
        self.assertEqual(website_signals(down)["error_rate"], 1.0)


class TestDiagnoseWebsite(WebsiteTestCase):
    def test_website_symptom_vs_backend_cause(self):
        # Website returns 500 while the payments backend is clearly
        # anomalous: the backend should rank as the likely cause.
        result = diagnose_website(
            self.url("/broken"), allow_private=True, timeout=5,
            services_current={
                "payments": {"error_rate": 0.9, "latency_p95_ms": 9000,
                             "log_burst_rate": 30.0, "saturation": 0.99}},
            services_baseline={
                "payments": {
                    "error_rate": {"mean": 0.01, "std": 0.01},
                    "latency_p95_ms": {"mean": 180, "std": 40},
                    "log_burst_rate": {"mean": 1.0, "std": 0.5},
                    "saturation": {"mean": 0.45, "std": 0.1}}})
        self.assertFalse(result["website"]["ok"])
        self.assertEqual(result["diagnosis"]["root_cause"], "payments")
        self.assertIn("symptom", result["interpretation"])

    def test_healthy_website_diagnosis(self):
        result = diagnose_website(self.url("/"), allow_private=True,
                                  timeout=5)
        self.assertTrue(result["website"]["ok"])
        self.assertIn("healthy", result["interpretation"])


class TestCliWebsite(WebsiteTestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_healthy_exit_0(self):
        code, out, _ = self.run_cli(
            ["website", self.url("/"), "--allow-private",
             "--expect-text", "Hello MicroRCA", "--timeout", "5"])
        self.assertEqual(code, 0)
        self.assertIn("Result: HEALTHY", out)
        self.assertIn("Title: Test Site", out)

    def test_cli_unhealthy_exit_1(self):
        code, out, _ = self.run_cli(
            ["website", self.url("/broken"), "--allow-private"])
        self.assertEqual(code, 1)
        self.assertIn("server_error", out)

    def test_cli_blocked_exit_2(self):
        code, _, err = self.run_cli(["website", self.url("/")])
        self.assertEqual(code, 2)
        self.assertIn("blocked_target", err)

    def test_cli_json(self):
        code, out, _ = self.run_cli(
            ["website", self.url("/"), "--allow-private", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["status"], 200)
        self.assertTrue(report["ok"])


class _ApiCase(unittest.TestCase):
    config = Config(host="127.0.0.1", port=0, log_level="CRITICAL")

    @classmethod
    def setUpClass(cls):
        cls.server = make_server(cls.config)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def post_json(self, payload, path="/website/check"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=10)
        try:
            conn.request("POST", path,
                         body=json.dumps(payload).encode(),
                         headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()


class TestApiWebsiteCheck(_ApiCase):
    def test_private_target_blocked_403(self):
        status, body = self.post_json({"url": "http://127.0.0.1:9/"})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "blocked_target")

    def test_metadata_target_blocked_403(self):
        status, body = self.post_json(
            {"url": "http://169.254.169.254/latest/meta-data/"})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "blocked_target")

    def test_invalid_url_400(self):
        status, body = self.post_json({"url": "ftp://example.com/"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "validation_error")

    def test_credentials_rejected_400(self):
        status, _ = self.post_json(
            {"url": "https://user:secret@example.com/"})
        self.assertEqual(status, 400)

    def test_missing_url_400(self):
        status, body = self.post_json({"expect_text": "x"})
        self.assertEqual(status, 400)
        self.assertIn("url is required", body["error"]["message"])

    def test_unknown_field_400(self):
        status, body = self.post_json(
            {"url": "https://example.com/", "allow_private": True})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "validation_error")

    def test_timeout_over_server_limit_400(self):
        status, body = self.post_json(
            {"url": "https://example.com/", "timeout": 999})
        self.assertEqual(status, 400)
        self.assertIn("server limit", body["error"]["message"])

    def test_dns_failure_reported_as_unhealthy_200(self):
        real_getaddrinfo = socket.getaddrinfo

        def fake_dns(host, *args, **kwargs):
            if host == "no-such-host.example":
                raise socket.gaierror("no such host")
            return real_getaddrinfo(host, *args, **kwargs)

        with mock.patch("microrca.website.socket.getaddrinfo",
                        side_effect=fake_dns):
            status, body = self.post_json(
                {"url": "https://no-such-host.example/"})
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertIn("dns_failure",
                      {f["code"] for f in body["findings"]})
        self.assertIn("request_id", body)

    def test_root_lists_website_endpoint(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=5)
        try:
            conn.request("GET", "/")
            body = json.loads(conn.getresponse().read())
        finally:
            conn.close()
        self.assertIn("POST /website/check", body["endpoints"])


class TestApiWebsiteDisabled(_ApiCase):
    config = Config(host="127.0.0.1", port=0, log_level="CRITICAL",
                    website_checks_enabled=False)

    def test_disabled_returns_403(self):
        status, body = self.post_json({"url": "https://example.com/"})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"],
                         "website_checks_disabled")

    def test_root_omits_website_endpoint(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=5)
        try:
            conn.request("GET", "/")
            body = json.loads(conn.getresponse().read())
        finally:
            conn.close()
        self.assertNotIn("POST /website/check", body["endpoints"])
        self.assertIn("POST /diagnose", body["endpoints"])


class TestWebsiteConfig(unittest.TestCase):
    def test_defaults(self):
        config = Config.from_env({})
        self.assertTrue(config.website_checks_enabled)
        self.assertEqual(config.website_timeout_seconds, 10)
        self.assertEqual(config.website_max_redirects, 5)

    def test_disable_via_env(self):
        config = Config.from_env({"MICRORCA_WEBSITE_CHECKS": "0"})
        self.assertFalse(config.website_checks_enabled)

    def test_invalid_env_rejected(self):
        from microrca.errors import ConfigurationError
        with self.assertRaises(ConfigurationError):
            Config.from_env({"MICRORCA_WEBSITE_CHECKS": "maybe"})
        with self.assertRaises(ConfigurationError):
            Config.from_env({"MICRORCA_WEBSITE_TIMEOUT_SECONDS": "999"})


if __name__ == "__main__":
    unittest.main()
