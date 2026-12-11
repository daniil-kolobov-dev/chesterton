"""Deterministic, dependency-free text embeddings.

A hashed bag of words + character trigrams (feature hashing), L2-normalised.
It needs no model download and no API key, and the exact same algorithm is
implemented in ``web/embed.js`` so the browser demo can embed a query and run
the same Relate vector index search as the CLI.

Why this is useful next to BM25: Relate's full-text index does not stem
("replay" does not match "replays").  Character trigrams do, and they are
tolerant to typos and identifiers such as ``opfs://`` or ``read_only``.  The
two rankings are fused with reciprocal rank fusion (see ``queries.ask``).
"""
from __future__ import annotations

import math
import re

DIM = 256
_TOKEN = re.compile(r"[a-z0-9]+")


def fnv1a(text: str) -> int:
    h = 0x811C9DC5
    for b in text.encode("utf-8"):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h


def features(text: str) -> list[str]:
    feats: list[str] = []
    for word in _TOKEN.findall(text.lower()):
        feats.append("w:" + word)
        padded = "#" + word + "#"
        for i in range(len(padded) - 2):
            feats.append("t:" + padded[i : i + 3])
    return feats


def embed(text: str, dim: int = DIM) -> list[float]:
    vec = [0.0] * dim
    for f in features(text):
        h = fnv1a(f)
        idx = h % dim
        sign = 1.0 if (h >> 16) & 1 else -1.0
        weight = 2.0 if f.startswith("w:") else 1.0
        vec[idx] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        vec[0] = 1.0
        return vec
    return [round(v / norm, 6) for v in vec]
