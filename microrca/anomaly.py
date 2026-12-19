"""4-signal anomaly scoring — stand-in for Isolation Forest + LSTM-AE.

Each service's four signals (error rate, latency p95, log burst rate,
saturation) are scored as z-scores against a baseline window, then
combined. This is a stand-in for the original Isolation Forest +
LSTM-Autoencoder detectors, not those models themselves.
"""

from __future__ import annotations

import math
from typing import Mapping, TypedDict

from .validation import SIGNALS

__all__ = ["SIGNALS", "zscore", "score_service", "score_all"]


class AnomalyResult(TypedDict):
    service: str
    signals: dict[str, float]
    combined: float


def zscore(value: float, mean: float, std: float) -> float:
    """Z-score with a safe fallback when the baseline has no spread."""
    if std <= 0:
        return 0.0 if value <= mean else 3.0
    return (value - mean) / std


def score_service(current: Mapping[str, float],
                  baseline: Mapping[str, Mapping[str, float]]) -> dict:
    """Score one service. Returns {signals: {signal: z}, combined: float}.

    Missing signals default to 0 (current) / mean 0, std 1 (baseline),
    matching the original behaviour. Input shape and finiteness
    are enforced upstream in :mod:`microrca.validation`.
    """
    scores: dict[str, float] = {}
    for signal in SIGNALS:
        base = baseline.get(signal, {})
        scores[signal] = round(
            zscore(float(current.get(signal, 0)),
                   float(base.get("mean", 0)),
                   float(base.get("std", 1))), 2)
    combined = round(
        math.sqrt(sum(v * v for v in scores.values()) / len(scores)), 2)
    return {"signals": scores, "combined": combined}


def score_all(services_current: Mapping[str, Mapping[str, float]],
              services_baseline: Mapping[str, Mapping[str, Mapping[str, float]]]
              ) -> list[AnomalyResult]:
    """Score every service; combined descending, service name as tie-break."""
    out: list[AnomalyResult] = []
    for service in sorted(services_current):
        result = score_service(services_current[service],
                               services_baseline.get(service, {}))
        out.append({"service": service, "signals": result["signals"],
                    "combined": result["combined"]})
    out.sort(key=lambda r: (-r["combined"], r["service"]))
    return out
