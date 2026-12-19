"""HTTP API using only the Python standard library.

Endpoints
---------
GET  /         service info and endpoint list
GET  /health   liveness: process is up
GET  /ready    readiness: config valid and pipeline callable
POST /diagnose run a diagnosis (JSON in, JSON out)
POST /website/check probe a website URL and report its health
                    (disable with MICRORCA_WEBSITE_CHECKS=0;
                    private/loopback targets are always blocked)

No web framework is used: the package has zero runtime dependencies,
so it installs and runs anywhere Python 3.10+ does. For
internet-facing deployment, put it behind a reverse proxy that
terminates TLS and enforces authentication and rate limits; this
server provides none of those (see README, "Deployment").
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .config import Config
from .diagnose import diagnose
from .errors import MicroRCAError, PayloadTooLargeError, ValidationError
from .observability import configure_logging
from .website import check_website

logger = logging.getLogger("microrca.api")

_ROUTES = {"/": {"GET"}, "/health": {"GET"}, "/ready": {"GET"},
           "/diagnose": {"POST"}, "/website/check": {"POST"}}
_ALLOWED_KEYS = {"incident_id", "logs", "log_lines", "services_current",
                 "current", "services_baseline", "baseline"}
_WEBSITE_KEYS = {"url", "expect_text", "timeout", "max_redirects"}


class _State:
    """Shared, thread-safe server state."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.started_at = time.monotonic()
        self.lock = threading.Lock()
        self.requests_total = 0
        self.errors_total = 0

    def record(self, status: int) -> None:
        with self.lock:
            self.requests_total += 1
            if status >= 400:
                self.errors_total += 1


def _request_id(header_value: str | None) -> str:
    if header_value:
        candidate = header_value.strip()
        if 0 < len(candidate) <= 128 and all(
                32 < ord(c) < 127 for c in candidate):
            return candidate
    return uuid.uuid4().hex


def _make_handler(state: _State) -> type[BaseHTTPRequestHandler]:
    config = state.config

    class Handler(BaseHTTPRequestHandler):
        server_version = f"MicroRCA/{__version__}"
        protocol_version = "HTTP/1.1"
        timeout = 30

        # -- plumbing -------------------------------------------------
        def log_message(self, format: str, *args: Any) -> None:
            pass  # structured logging below replaces the default

        def _send_json(self, status: int, payload: dict,
                       request_id: str, started: float,
                       extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Request-Id", request_id)
            self.send_header("X-Response-Time-Ms", str(duration_ms))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            if config.cors_origin:
                self.send_header("Access-Control-Allow-Origin",
                                 config.cors_origin)
                self.send_header("Vary", "Origin")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            state.record(status)
            logger.info("request", extra={
                "request_id": request_id, "method": self.command,
                "path": urlsplit(self.path).path, "status": status,
                "duration_ms": duration_ms})

        def _send_error(self, status: int, code: str, message: str,
                        request_id: str, started: float,
                        extra_headers: dict[str, str] | None = None) -> None:
            self._send_json(status, {"error": {
                "code": code, "message": message,
                "request_id": request_id}}, request_id, started,
                extra_headers)

        # -- routing --------------------------------------------------
        def _dispatch(self) -> None:
            started = time.perf_counter()
            request_id = _request_id(self.headers.get("X-Request-Id"))
            path = urlsplit(self.path).path
            if len(path) > 1:
                path = path.rstrip("/") or "/"
            try:
                if path not in _ROUTES:
                    self._send_error(404, "not_found",
                                     f"no such route: {path}",
                                     request_id, started)
                    return
                allowed = _ROUTES[path]
                if self.command == "OPTIONS" and config.cors_origin:
                    self._send_json(204, {}, request_id, started, {
                        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                        "Access-Control-Allow-Headers":
                            "Content-Type, X-Request-Id",
                        "Access-Control-Max-Age": "600"})
                    return
                if self.command not in allowed:
                    self._send_error(
                        405, "method_not_allowed",
                        f"{self.command} not allowed on {path}",
                        request_id, started,
                        {"Allow": ", ".join(sorted(allowed))})
                    return
                if path == "/":
                    self._send_json(200, {
                        "service": "microrca", "version": __version__,
                        "description": (
                            "Root-cause analysis for microservice "
                            "incidents. Independent implementation "
                            "with dependency-free stand-in models "
                            "and synthetic data; see README."),
                        "endpoints": ["GET /health", "GET /ready",
                                      "POST /diagnose"] + (
                            ["POST /website/check"]
                            if config.website_checks_enabled else []),
                    }, request_id, started)
                elif path == "/health":
                    self._send_json(200, {
                        "status": "ok", "service": "microrca",
                        "version": __version__,
                        "uptime_seconds": round(
                            time.monotonic() - state.started_at, 1),
                        "requests_total": state.requests_total,
                        "errors_total": state.errors_total,
                    }, request_id, started)
                elif path == "/ready":
                    diagnose([], {}, {}, "readiness-check", config=config)
                    self._send_json(200, {
                        "status": "ready",
                        "checks": {"config": "ok", "pipeline": "ok"},
                    }, request_id, started)
                elif path == "/website/check":
                    self._handle_website_check(request_id, started)
                else:  # POST /diagnose
                    self._handle_diagnose(request_id, started)
            except (BrokenPipeError, ConnectionResetError):
                pass  # client went away; nothing useful left to send
            except MicroRCAError as exc:
                self._send_error(exc.http_status, exc.code, str(exc),
                                 request_id, started)
            except Exception:  # noqa: BLE001 - last-resort guard
                logger.exception("unhandled error",
                                 extra={"request_id": request_id})
                self._send_error(500, "internal_error",
                                 "internal server error",
                                 request_id, started)

        def _read_json_payload(self, request_id: str,
                               started: float) -> dict | None:
            """Read and parse a JSON object body.

            Returns the payload, or None after sending the error
            response (415/411/400/413, same codes as /diagnose has
            always used). Raises ValidationError for a non-object.
            """
            content_type = (self.headers.get("Content-Type") or "")
            media_type = content_type.split(";")[0].strip().lower()
            if media_type != "application/json":
                self._send_error(
                    415, "unsupported_media_type",
                    "Content-Type must be application/json",
                    request_id, started)
                return None
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                self._send_error(411, "length_required",
                                 "Content-Length header is required",
                                 request_id, started)
                return None
            try:
                length = int(raw_length)
            except ValueError:
                self._send_error(400, "invalid_content_length",
                                 "Content-Length must be an integer",
                                 request_id, started)
                return None
            if length < 0:
                self._send_error(400, "invalid_content_length",
                                 "Content-Length must not be negative",
                                 request_id, started)
                return None
            if length > config.max_body_bytes:
                raise PayloadTooLargeError(
                    f"request body is {length} bytes; "
                    f"limit is {config.max_body_bytes}")
            raw = self.rfile.read(length) if length else b""
            if len(raw) != length:
                self._send_error(400, "incomplete_body",
                                 "request body ended early",
                                 request_id, started)
                return None
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_error(400, "invalid_json",
                                 f"request body is not valid JSON: {exc}",
                                 request_id, started)
                return None
            if not isinstance(payload, dict):
                raise ValidationError("request body must be a JSON object")
            return payload

        def _handle_diagnose(self, request_id: str, started: float) -> None:
            payload = self._read_json_payload(request_id, started)
            if payload is None:
                return
            unknown = set(payload) - _ALLOWED_KEYS
            if unknown:
                raise ValidationError(
                    f"unknown fields {sorted(unknown)}; "
                    f"allowed: {sorted(_ALLOWED_KEYS)}")
            logs = _pick(payload, "logs", "log_lines", [])
            current = _pick(payload, "services_current", "current", {})
            baseline = _pick(payload, "services_baseline", "baseline", {})
            if not logs and not current:
                self._send_error(
                    400, "empty_input",
                    "provide at least one of: logs, services_current",
                    request_id, started)
                return
            result = diagnose(logs, current, baseline,
                              payload.get("incident_id", "INC-?"),
                              config=config)
            result["request_id"] = request_id
            self._send_json(200, result, request_id, started)

        def _handle_website_check(self, request_id: str,
                                  started: float) -> None:
            if not config.website_checks_enabled:
                self._send_error(
                    403, "website_checks_disabled",
                    "website checks are disabled on this server "
                    "(MICRORCA_WEBSITE_CHECKS=0)",
                    request_id, started)
                return
            payload = self._read_json_payload(request_id, started)
            if payload is None:
                return
            unknown = set(payload) - _WEBSITE_KEYS
            if unknown:
                raise ValidationError(
                    f"unknown fields {sorted(unknown)}; "
                    f"allowed: {sorted(_WEBSITE_KEYS)}")
            if "url" not in payload:
                raise ValidationError("url is required")
            timeout = payload.get(
                "timeout", float(config.website_timeout_seconds))
            if (isinstance(timeout, (int, float))
                    and not isinstance(timeout, bool)
                    and timeout > config.website_timeout_seconds):
                raise ValidationError(
                    "timeout exceeds the server limit of "
                    f"{config.website_timeout_seconds} seconds")
            # allow_private is deliberately not accepted from callers:
            # the API must never be usable to reach internal targets.
            report = check_website(
                payload["url"],
                expect_text=payload.get("expect_text"),
                timeout=timeout,
                max_redirects=payload.get(
                    "max_redirects", config.website_max_redirects),
                max_body_bytes=config.website_max_body_bytes,
                allow_private=False)
            report["request_id"] = request_id
            # 200 means the check ran; report["ok"] says whether the
            # website is healthy. Blocked/invalid targets raise and
            # are mapped to 403/400 by the dispatcher.
            self._send_json(200, report, request_id, started)

        do_GET = _dispatch
        do_POST = _dispatch
        do_PUT = _dispatch
        do_PATCH = _dispatch
        do_DELETE = _dispatch
        do_OPTIONS = _dispatch
        do_HEAD = _dispatch

    return Handler


def _pick(payload: dict, canonical: str, alias: str, default: Any) -> Any:
    if canonical in payload and alias in payload:
        raise ValidationError(
            f"provide only one of {canonical!r} and {alias!r}")
    if canonical in payload:
        return payload[canonical]
    return payload.get(alias, default)


def make_server(config: Config | None = None) -> ThreadingHTTPServer:
    """Create (but do not start) the API server. Port 0 = ephemeral."""
    cfg = (config or Config.from_env()).validate()
    configure_logging(cfg.log_level)
    server = ThreadingHTTPServer((cfg.host, cfg.port),
                                 _make_handler(_State(cfg)))
    server.daemon_threads = True
    return server


def serve(config: Config | None = None) -> None:
    """Run the API until SIGINT/SIGTERM, then shut down gracefully."""
    cfg = (config or Config.from_env()).validate()
    server = make_server(cfg)
    host, port = server.server_address[:2]
    logger.info(f"microrca {__version__} listening on http://{host}:{port}")

    def _shutdown(signum: int, _frame: Any) -> None:
        logger.info(f"received signal {signum}; shutting down")
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _shutdown)
        except (ValueError, OSError):
            pass  # not the main thread (e.g. under a test runner)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        logger.info("shutdown complete")
