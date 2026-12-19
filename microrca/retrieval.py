"""Retrieval over log templates — TF-IDF stand-in for Sentence-BERT.

TF-IDF cosine similarity over parsed templates. This is a stand-in for
Sentence-BERT embeddings, not Sentence-BERT itself: swap ``embed()`` for
a sentence-transformers model and the rest of the pipeline is unchanged.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import TypedDict

from .parser import Template

_TOKEN = re.compile(r"[a-z0-9_<>]+")


class RetrievalHit(TypedDict):
    score: float
    template: str
    count: int


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def build_index(
        templates: list[Template]) -> tuple[dict[str, float],
                                             list[dict[str, float]]]:
    """Build a TF-IDF index over template strings. Returns (idf, vectors)."""
    docs = [_tokens(t["template"]) for t in templates]
    n = len(docs)
    df: Counter[str] = Counter()
    for tokens in docs:
        for tok in set(tokens):
            df[tok] += 1
    idf = {tok: math.log((n + 1) / (count + 1)) + 1.0
           for tok, count in df.items()}
    vectors: list[dict[str, float]] = []
    for tokens in docs:
        if not tokens:
            vectors.append({})
            continue
        tf = Counter(tokens)
        vec = {tok: (count / len(tokens)) * idf[tok]
               for tok, count in tf.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        vectors.append({tok: v / norm for tok, v in vec.items()})
    return idf, vectors


def embed(text: str, idf: dict[str, float]) -> dict[str, float]:
    """Embed a query string into the same TF-IDF space."""
    tokens = _tokens(text)
    if not tokens:
        return {}
    tf = Counter(tokens)
    vec = {tok: (count / len(tokens)) * idf.get(tok, math.log(2) + 1.0)
           for tok, count in tf.items()}
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {tok: v / norm for tok, v in vec.items()}


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(tok, 0.0) for tok, v in a.items())


def retrieve(query: str, templates: list[Template],
             idf: dict[str, float], vectors: list[dict[str, float]],
             top_k: int = 3) -> list[RetrievalHit]:
    """Return the top_k most similar templates to the query.

    Deterministic ordering: score descending, then template text.
    """
    if top_k < 1 or not query.strip() or not templates:
        return []
    q = embed(query, idf)
    if not q:
        return []
    scored = [(_cosine(q, vec), t) for vec, t in zip(vectors, templates)]
    scored.sort(key=lambda s: (-s[0], s[1]["template"]))
    return [{"score": round(score, 3), "template": t["template"],
             "count": t["count"]}
            for score, t in scored[:top_k] if score > 0]
