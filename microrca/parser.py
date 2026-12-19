"""Log template mining — Drain-style stand-in for Drain3.

Masks variables (numbers, IPs, UUIDs, hex) and groups log lines into
templates by their constant parts. This is a lightweight stand-in for
Drain3, not Drain3 itself; see the README roadmap for the swap-in point.
"""

from __future__ import annotations

import re
from typing import Iterable, TypedDict


class Template(TypedDict):
    template: str
    count: int
    examples: list[str]
    services: list[str]


_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\s+")

_VAR_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<IP>"),
    (re.compile(
        r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<UUID>"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<HEX>"),
    # No trailing \b: "5000ms" must mask the digits too.
    (re.compile(r"\d+"), "<NUM>"),
]

_MAX_EXAMPLES = 3


def strip_timestamp(line: str) -> str:
    """Drop a leading ISO-8601 timestamp; it is not part of the template."""
    return _TIMESTAMP.sub("", line)


def mask_variables(line: str) -> str:
    """Replace variable tokens with placeholders, keeping constants."""
    out = line
    for pattern, placeholder in _VAR_PATTERNS:
        out = pattern.sub(placeholder, out)
    return out


def parse_logs(lines: Iterable[str]) -> list[Template]:
    """Group log lines into templates, most frequent first.

    Ordering is deterministic: count descending, then template text.
    Blank lines are ignored. Callers are responsible for size limits
    (see :mod:`microrca.validation`); this function assumes strings.
    """
    grouped: dict[str, dict] = {}
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        body = strip_timestamp(line)
        template = mask_variables(body)
        entry = grouped.setdefault(template, {
            "template": template, "count": 0, "examples": [],
            "services": set(),
        })
        entry["count"] += 1
        if len(entry["examples"]) < _MAX_EXAMPLES:
            entry["examples"].append(line)
        parts = body.split()
        entry["services"].add(parts[0] if parts else "unknown")
    out = sorted(grouped.values(),
                 key=lambda t: (-t["count"], t["template"]))
    return [{
        "template": e["template"],
        "count": e["count"],
        "examples": e["examples"],
        "services": sorted(e["services"]),
    } for e in out]
