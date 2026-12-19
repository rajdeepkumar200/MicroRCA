"""Typed errors for MicroRCA.

Library code raises these instead of bare ``ValueError``/``TypeError`` so
callers (the HTTP API, the CLI) can map failures to stable error codes
without string-matching exception messages.
"""

from __future__ import annotations


class MicroRCAError(Exception):
    """Base class for all expected MicroRCA failures."""

    code = "microrca_error"
    http_status = 500


class ValidationError(MicroRCAError, ValueError):
    """Caller supplied invalid input (wrong type, shape or value)."""

    code = "validation_error"
    http_status = 400


class PayloadTooLargeError(ValidationError):
    """Caller input exceeded a configured size limit."""

    code = "payload_too_large"
    http_status = 413


class ConfigurationError(MicroRCAError):
    """Environment / configuration is invalid; raised at startup."""

    code = "configuration_error"
    http_status = 500


class BlockedTargetError(ValidationError):
    """Caller asked us to fetch a non-public (SSRF-risk) target."""

    code = "blocked_target"
    http_status = 403
