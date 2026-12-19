"""4-signal root-cause ranking — weighted stand-in for the XGBoost ranker.

Weighted combination of the four anomaly signals, in the spirit of the
original 4-signal XGBoost ranker. This is a hand-weighted stand-in, not
a trained XGBoost model. Two additions mirror how the real system
separates cause from symptom:

1. Z-scores are capped at 10, so no single extreme signal dominates.
2. Retrieved past incidents carry a known root cause (the RAG knowledge
   base): when a log template matches a known failure signature, its
   service gets a knowledge boost. A victim service can be more
   anomalous than the cause — the knowledge base tells them apart.
"""

from __future__ import annotations

from typing import TypedDict

from .anomaly import AnomalyResult
from .retrieval import RetrievalHit

WEIGHTS: dict[str, float] = {
    "error_rate": 0.35,
    "latency_p95_ms": 0.30,
    "log_burst_rate": 0.20,
    "saturation": 0.15,
}

Z_CAP = 10.0
RETRIEVAL_WEIGHT = 3.0
KNOWLEDGE_WEIGHT = 4.0
CONFIDENCE_SCALE = 20.0

# Past-incident signatures -> known root cause service. In production
# this table is replaced by retrieved, labelled past incidents.
KNOWLEDGE_BASE: list[tuple[str, str]] = [
    ("connection pool exhausted", "payments"),
    ("payment timeout", "payments"),
    ("slow query", "database"),
    ("nullpointerexception", "checkout"),
    ("request failed status=500", "checkout"),
    ("evicted", "cache"),
    ("cache miss rate", "cache"),
]

_KNOWN_SERVICES = frozenset({
    "payments", "checkout", "search", "inventory", "auth", "orders",
    "gateway", "database", "cache", "notifications",
})


class RankedCause(TypedDict):
    service: str
    score: float
    confidence: float
    top_signal: str
    evidence: dict


def rank(anomaly_results: list[AnomalyResult],
         retrieval_hits: list[RetrievalHit]) -> list[RankedCause]:
    """Rank candidate root causes, best first (name breaks ties)."""
    retrieval_boost: dict[str, float] = {}
    knowledge_boost: dict[str, int] = {}
    for hit in retrieval_hits:
        template = hit["template"]
        for service in _services_in_template(template):
            retrieval_boost[service] = (
                retrieval_boost.get(service, 0.0) + hit["score"])
        lowered = template.lower()
        for signature, service in KNOWLEDGE_BASE:
            if signature in lowered:
                knowledge_boost[service] = knowledge_boost.get(service, 0) + 1

    ranked: list[RankedCause] = []
    for result in anomaly_results:
        service = result["service"]
        weighted = sum(
            WEIGHTS[s] * min(Z_CAP, max(0.0, result["signals"][s]))
            for s in WEIGHTS)
        boost = retrieval_boost.get(service, 0.0)
        knowledge = knowledge_boost.get(service, 0) * KNOWLEDGE_WEIGHT
        score = round(weighted + RETRIEVAL_WEIGHT * boost + knowledge, 3)
        # Deterministic top signal: highest z, signal name breaks ties.
        top_signal = sorted(
            result["signals"],
            key=lambda s: (-result["signals"][s], s))[0]
        ranked.append({
            "service": service,
            "score": score,
            "confidence": round(min(0.99, score / CONFIDENCE_SCALE), 2),
            "top_signal": top_signal,
            "evidence": {
                "signals": result["signals"],
                "retrieval_boost": round(boost, 3),
                "knowledge_hits": knowledge_boost.get(service, 0),
            },
        })
    ranked.sort(key=lambda r: (-r["score"], r["service"]))
    return ranked


def _services_in_template(template: str) -> list[str]:
    """Crude service extraction: tokens that look like service names."""
    return sorted({tok for tok in template.lower().replace("_", " ").split()
                   if tok in _KNOWN_SERVICES})
