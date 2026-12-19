"""Bounded, local scoring of fresh retrieval candidates."""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict

from paper_rag.reranker import DEFAULT_RERANKER_MODEL


class SearchStopped(Exception):
    """A superseded search should not schedule more CPU work."""


class Memo:
    """Process-local LRU. No document text, query text or result lists are stored."""

    def __init__(self, capacity, ttl=600):
        self.capacity, self.ttl = capacity, ttl
        self.lock = threading.Lock()
        self.entries = OrderedDict()

    def get(self, key):
        with self.lock:
            record = self.entries.get(key)
            if record and time.monotonic() - record[0] < self.ttl:
                self.entries.move_to_end(key)
                return record[1]
            self.entries.pop(key, None)

    def put(self, key, value):
        with self.lock:
            self.entries[key] = time.monotonic(), value
            self.entries.move_to_end(key)
            while len(self.entries) > self.capacity:
                self.entries.popitem(last=False)

    def clear(self):
        with self.lock:
            self.entries.clear()


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).digest()


# Calibrated only for the bundled BGE model. Scores are not probabilities.
WEAK_BEST = 0.80
BATCH_SIZE = 8


def recall_size(top_k, multiplier):
    """Do not make a short result list a shallow search, especially in MCP and quick search."""
    return min(50, max(30, top_k * multiplier))


def by_library(hits):
    # Preserve the within-library recall order and the production model's
    # native batch boundaries. INT8 scores depend on the other texts in a batch.
    pools = {}
    for hit in hits:
        pools.setdefault(hit.kb, []).append(hit)
    return pools


def batches(pool):
    for i in range(0, len(pool), BATCH_SIZE):
        yield pool[i:i + BATCH_SIZE]


def batch_key(model_query, group):
    return model_query, tuple(
        (hit.kb, digest(hit.project), hit.source_revision, hit.review_version, digest(hit.content))
        for hit in group
    )


def needs_more(model_name, mode, pool):
    return (model_name == DEFAULT_RERANKER_MODEL and mode in {"hybrid", "semantic"} and bool(pool)
            and max(hit.rerank_score for hit in pool) < WEAK_BEST)


def admit_supplements(pools, additions):
    """Protect the original top ten from marginally higher-scored tail passages.

    At most two may compete, and only when they outrank the best initial
    evidence or have a positive BGE logit. Ignore tiny scores even when the
    entire first pool is weak. The cutoff is specific to the bundled model.
    """
    best = max(h.rerank_score for pool in pools.values() for h in pool)
    threshold = max(0.10, min(0.50, best))
    eligible = [h for extra in additions.values() for h in extra if h.rerank_score > threshold]
    for hit in sorted(eligible, key=lambda h: -h.rerank_score)[:2]:
        pools[hit.kb].append(hit)


def combine(pools, top_k):
    """Match the original per-library tie breaking before comparing the two sets."""
    ranked = []
    for kb in ("theory", "primary"):
        pool = pools.get(kb, [])
        pool.sort(key=lambda h: (-h.rerank_score, -h.score, h.doc_id, h.chunk_index))
        ranked.extend(pool[:top_k])
    ranked.sort(key=lambda h: -h.rerank_score)
    return ranked[:top_k]
