"""Input validation shared by the library, API and CLI.

All caller-controlled data passes through here before it reaches the
pipeline: types are checked strictly (``bool`` is not a number, a string
is not a list of log lines), numbers must be finite, and every collection
has a size limit from :class:`~microrca.config.Config`.
"""

from __future__ import annotations

import math
from typing import Any

from .config import Config
from .errors import PayloadTooLargeError, ValidationError

SIGNALS = ("error_rate", "latency_p95_ms", "log_burst_rate", "saturation")

_MAX_SERVICE_NAME = 128


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_incident_id(value: Any, config: Config) -> str:
    if value is None:
        return "INC-?"
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("incident_id must be a non-empty string")
    value = value.strip()
    if len(value) > config.max_incident_id_length:
        raise PayloadTooLargeError(
            f"incident_id exceeds {config.max_incident_id_length} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValidationError("incident_id must not contain control characters")
    return value


def validate_log_lines(value: Any, config: Config) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValidationError("logs must be a list of strings")
    if len(value) > config.max_log_lines:
        raise PayloadTooLargeError(
            f"logs has {len(value)} lines; limit is {config.max_log_lines}")
    lines: list[str] = []
    for i, line in enumerate(value):
        if not isinstance(line, str):
            raise ValidationError(f"logs[{i}] must be a string")
        if len(line) > config.max_line_length:
            raise PayloadTooLargeError(
                f"logs[{i}] is {len(line)} characters; "
                f"limit is {config.max_line_length}")
        lines.append(line)
    return lines


def _validate_service_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValidationError("service names must be non-empty strings")
    name = name.strip()
    if len(name) > _MAX_SERVICE_NAME:
        raise PayloadTooLargeError(
            f"service name exceeds {_MAX_SERVICE_NAME} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValidationError(
            f"service name {name!r} contains control characters")
    return name


def validate_current(value: Any, config: Config) -> dict[str, dict[str, float]]:
    """Validate ``{service: {signal: number}}`` current-signal snapshots."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValidationError("services_current must be an object")
    if len(value) > config.max_services:
        raise PayloadTooLargeError(
            f"services_current has {len(value)} services; "
            f"limit is {config.max_services}")
    out: dict[str, dict[str, float]] = {}
    for raw_name, signals in value.items():
        name = _validate_service_name(raw_name)
        if not isinstance(signals, dict):
            raise ValidationError(f"services_current[{name!r}] must be an object")
        unknown = set(signals) - set(SIGNALS)
        if unknown:
            raise ValidationError(
                f"services_current[{name!r}] has unknown signals "
                f"{sorted(unknown)}; allowed: {list(SIGNALS)}")
        cleaned: dict[str, float] = {}
        for signal, number in signals.items():
            if not _is_number(number) or not math.isfinite(number):
                raise ValidationError(
                    f"services_current[{name!r}][{signal!r}] must be a "
                    "finite number")
            if number < 0:
                raise ValidationError(
                    f"services_current[{name!r}][{signal!r}] must be >= 0")
            cleaned[signal] = float(number)
        out[name] = cleaned
    return out


def validate_baseline(
        value: Any, config: Config) -> dict[str, dict[str, dict[str, float]]]:
    """Validate ``{service: {signal: {"mean": n, "std": n}}}`` baselines."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValidationError("services_baseline must be an object")
    if len(value) > config.max_services:
        raise PayloadTooLargeError(
            f"services_baseline has {len(value)} services; "
            f"limit is {config.max_services}")
    out: dict[str, dict[str, dict[str, float]]] = {}
    for raw_name, signals in value.items():
        name = _validate_service_name(raw_name)
        if not isinstance(signals, dict):
            raise ValidationError(
                f"services_baseline[{name!r}] must be an object")
        unknown = set(signals) - set(SIGNALS)
        if unknown:
            raise ValidationError(
                f"services_baseline[{name!r}] has unknown signals "
                f"{sorted(unknown)}; allowed: {list(SIGNALS)}")
        cleaned: dict[str, dict[str, float]] = {}
        for signal, stats in signals.items():
            if not isinstance(stats, dict):
                raise ValidationError(
                    f"services_baseline[{name!r}][{signal!r}] must be an "
                    'object with "mean" and "std"')
            extra = set(stats) - {"mean", "std"}
            if extra:
                raise ValidationError(
                    f"services_baseline[{name!r}][{signal!r}] has unknown "
                    f"keys {sorted(extra)}")
            mean, std = stats.get("mean", 0), stats.get("std", 1)
            for label, number in (("mean", mean), ("std", std)):
                if not _is_number(number) or not math.isfinite(number):
                    raise ValidationError(
                        f"services_baseline[{name!r}][{signal!r}][{label!r}] "
                        "must be a finite number")
            if std < 0:
                raise ValidationError(
                    f"services_baseline[{name!r}][{signal!r}]['std'] "
                    "must be >= 0")
            cleaned[signal] = {"mean": float(mean), "std": float(std)}
        out[name] = cleaned
    return out
