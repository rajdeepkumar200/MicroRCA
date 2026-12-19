"""Runtime configuration, read from the environment.

Every limit that protects the process from oversized or malformed input
lives here, with a safe default. Invalid values fail fast at startup with
a clear message instead of being silently ignored.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from .errors import ConfigurationError

_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _env_int(env: dict[str, str], name: str, default: int,
             minimum: int, maximum: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigurationError(f"{name} must be an integer, got {raw!r}") from None
    if not minimum <= value <= maximum:
        raise ConfigurationError(
            f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


def _env_bool(env: dict[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ConfigurationError(
        f"{name} must be a boolean (1/0, true/false, yes/no, on/off), "
        f"got {raw!r}")


@dataclass(frozen=True)
class Config:
    """Immutable runtime settings. Construct via :meth:`from_env`."""

    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    max_body_bytes: int = 1_000_000
    max_log_lines: int = 10_000
    max_line_length: int = 8_192
    max_services: int = 200
    max_incident_id_length: int = 128
    # Empty string = CORS disabled (the safe default). Set to an exact
    # origin such as "https://example.com" to allow browser calls.
    cors_origin: str = ""
    # Website health checks (POST /website/check). The endpoint
    # fetches caller-supplied URLs, so it can be disabled entirely;
    # private/loopback targets are blocked regardless (see
    # microrca/website.py). The CLI check is a local operator action
    # and is not affected by this flag.
    website_checks_enabled: bool = True
    website_timeout_seconds: int = 10
    website_max_redirects: int = 5
    website_max_body_bytes: int = 524_288

    def validate(self) -> "Config":
        if not self.host or any(c.isspace() for c in self.host):
            raise ConfigurationError(f"invalid host: {self.host!r}")
        if not 0 <= self.port <= 65_535:
            raise ConfigurationError(f"port out of range: {self.port}")
        if self.log_level not in _LOG_LEVELS:
            raise ConfigurationError(
                f"log_level must be one of {_LOG_LEVELS}, got {self.log_level!r}")
        for name in ("max_body_bytes", "max_log_lines", "max_line_length",
                     "max_services", "max_incident_id_length"):
            if getattr(self, name) < 1:
                raise ConfigurationError(f"{name} must be >= 1")
        if self.cors_origin and not self.cors_origin.startswith(
                ("http://", "https://")):
            raise ConfigurationError(
                "cors_origin must be empty or an http(s) origin, "
                f"got {self.cors_origin!r}")
        if not isinstance(self.website_checks_enabled, bool):
            raise ConfigurationError(
                "website_checks_enabled must be a boolean")
        if not 1 <= self.website_timeout_seconds <= 60:
            raise ConfigurationError(
                "website_timeout_seconds must be between 1 and 60")
        if not 0 <= self.website_max_redirects <= 10:
            raise ConfigurationError(
                "website_max_redirects must be between 0 and 10")
        if not 1_024 <= self.website_max_body_bytes <= 5_000_000:
            raise ConfigurationError(
                "website_max_body_bytes must be between 1024 and "
                "5000000")
        return self

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Config":
        """Build a config from ``MICRORCA_*`` environment variables."""
        env = dict(os.environ if env is None else env)
        level = env.get("MICRORCA_LOG_LEVEL", "INFO").strip().upper() or "INFO"
        return cls(
            host=env.get("MICRORCA_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_env_int(env, "MICRORCA_PORT", 8000, 0, 65_535),
            log_level=level,
            max_body_bytes=_env_int(env, "MICRORCA_MAX_BODY_BYTES",
                                    1_000_000, 1_024, 100_000_000),
            max_log_lines=_env_int(env, "MICRORCA_MAX_LOG_LINES",
                                   10_000, 1, 1_000_000),
            max_line_length=_env_int(env, "MICRORCA_MAX_LINE_LENGTH",
                                     8_192, 64, 1_000_000),
            max_services=_env_int(env, "MICRORCA_MAX_SERVICES", 200, 1, 10_000),
            cors_origin=env.get("MICRORCA_CORS_ORIGIN", "").strip(),
            website_checks_enabled=_env_bool(
                env, "MICRORCA_WEBSITE_CHECKS", True),
            website_timeout_seconds=_env_int(
                env, "MICRORCA_WEBSITE_TIMEOUT_SECONDS", 10, 1, 60),
            website_max_redirects=_env_int(
                env, "MICRORCA_WEBSITE_MAX_REDIRECTS", 5, 0, 10),
            website_max_body_bytes=_env_int(
                env, "MICRORCA_WEBSITE_MAX_BODY_BYTES",
                524_288, 1_024, 5_000_000),
        ).validate()
