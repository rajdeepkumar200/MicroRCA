"""Diagnosis orchestrator: parse → retrieve → score → rank → explain.

This is the single entry point used by the library, the HTTP API and
the CLI. All caller input is validated here, so every surface gets the
same limits and error behaviour.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from . import anomaly, parser, ranker, retrieval
from .config import Config
from .validation import (validate_baseline, validate_current,
                         validate_incident_id, validate_log_lines)

logger = logging.getLogger("microrca")


def diagnose(log_lines: Any, services_current: Any = None,
             services_baseline: Any = None,
             incident_id: Any = "INC-?",
             config: Config | None = None) -> dict:
    """Run the full pipeline and return a JSON-serialisable diagnosis.

    Parameters
    ----------
    log_lines:
        List of raw log-line strings (may be empty if metrics are given).
    services_current:
        ``{service: {signal: value}}`` for the four signals in
        :data:`microrca.validation.SIGNALS`. May be empty/``None``.
    services_baseline:
        ``{service: {signal: {"mean": m, "std": s}}}``. May be
        empty/``None``; missing baselines fall back to mean 0, std 1.
    incident_id:
        Caller-supplied identifier, echoed back in the result.
    config:
        Limits to enforce; defaults to :class:`Config` defaults (not the
        environment, so library calls are deterministic).

    Raises :class:`~microrca.errors.ValidationError` (or its
    ``PayloadTooLargeError`` subclass) on invalid or oversized input.
    Empty input is safe: it returns ``root_cause: None`` rather than
    raising. (The HTTP API is stricter and rejects fully empty requests.)
    """
    cfg = (config or Config()).validate()
    incident = validate_incident_id(incident_id, cfg)
    lines = validate_log_lines(log_lines, cfg)
    current = validate_current(services_current, cfg)
    baseline = validate_baseline(services_baseline, cfg)

    started = time.perf_counter()
    templates = parser.parse_logs(lines)
    idf, vectors = retrieval.build_index(templates)
    query = " ".join(t["template"] for t in templates[:5])
    hits = retrieval.retrieve(query, templates, idf, vectors, top_k=5)
    anomalies = anomaly.score_all(current, baseline)
    ranked = ranker.rank(anomalies, hits)
    elapsed_ms = (time.perf_counter() - started) * 1000

    warnings: list[str] = []
    if not current:
        warnings.append(
            "no service metrics supplied (services_current); "
            "root-cause ranking is unavailable")
    if not any(line.strip() for line in lines):
        warnings.append(
            "no log lines supplied; template/retrieval evidence is empty")
    if current and not baseline:
        warnings.append(
            "no baseline supplied (services_baseline); "
            "default mean/std used for z-scores")

    top = ranked[0] if ranked else None
    result = {
        "incident_id": incident,
        "diagnosis_ms": round(elapsed_ms, 1),
        "under_3s": elapsed_ms < 3000,
        "templates_found": len(templates),
        "top_templates": templates[:5],
        "similar_incidents": hits,
        "anomalies": anomalies,
        "ranking": ranked,
        "root_cause": top["service"] if top else None,
        "confidence": top["confidence"] if top else 0.0,
        "explanation": (_explain(top, anomalies) if top
                        else "No anomalous service found."),
        "warnings": warnings,
    }
    logger.info("diagnosis complete", extra={
        "incident_id": incident,
        "root_cause": result["root_cause"],
        "duration_ms": result["diagnosis_ms"],
    })
    return result


def _explain(top: ranker.RankedCause,
             anomalies: list[anomaly.AnomalyResult]) -> str:
    service = top["service"]
    detail = next((a for a in anomalies if a["service"] == service), None)
    sig = top["top_signal"].replace("_", " ")
    signals = ", ".join(
        f"{k.replace('_', ' ')} z={v}"
        for k, v in detail["signals"].items()) if detail else ""
    return (f"Most likely root cause: {service} "
            f"(confidence {top['confidence']:.0%}). "
            f"Strongest signal is {sig}. {signals}.")
