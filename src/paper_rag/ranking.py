"""Bounded, local scoring of fresh retrieval candidates."""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict

from paper_rag import evidence_order
from paper_rag.reranker import DEFAULT_RERANKER_MODEL


class SearchStopped(Exception):
    """A superseded search should not schedule more CPU work."""


class _Pending:
    def __init__(self):
        self.ready = threading.Event()
        self.value = None


class Memo:
    """Process-local LRU. No document text, query text or result lists are stored."""

    _worker = threading.local()

    def __init__(self, capacity, ttl=600):
        self.capacity, self.ttl = capacity, ttl
        self.lock = threading.RLock()
        self.entries = OrderedDict()
        self._pending = {}
        self._model = None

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
            self._pending.clear()
            self._model = None

    def get_or_compute(self, key, model, compute, check=None):
        """Return (numeric value, reused). Only identical model inputs can wait together."""
        # A model loading callback can re-enter search while holding a model lock.
        # Never wait on our own work or a different worker waiting for that lock.
        if getattr(self._worker, "active", False):
            if check:
                check()
            return compute(), False
        while True:
            if check:
                check()
            with self.lock:
                if self._model is not model:
                    self.clear()
                    self._model = model
                value = self.get(key)
                if value is not None:
                    return value, True
                pending = self._pending.get(key)
                if pending is None:
                    # Overflow requests can still compute, without growing the map.
                    if len(self._pending) < self.capacity:
                        pending = self._pending[key] = _Pending()
                    break
            while not pending.ready.wait(0.05 if check else None):
                check()
            if pending.value is not None:
                if check:
                    check()
                return pending.value, True
            # The producer failed. Retry under this request's own cancellation
            # and progress callbacks. Never retain exceptions or their frames.

        self._worker.active = True
        try:
            value = compute()
        finally:
            self._worker.active = False
            if pending is not None:
                with self.lock:
                    pending.value = value
                    pending.ready.set()
                    # A clear or model replacement detaches old producers.
                    if self._pending.get(key) is pending:
                        del self._pending[key]
                        if value is not None:
                            self.put(key, value)
        if check:
            check()
        return value, False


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
        (hit.kb, digest(hit.project), digest(hit.relative_path), hit.chunk_index,
         hit.source_revision, hit.review_version, digest(hit.content))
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


def primary_source_tier(hit, cleaned_keys=None):
    """Classify a primary-KB hit into the four evidence priority tiers."""
    if getattr(hit, "kb", "") != "primary":
        return ""
    from paper_rag.store import normalize_nfc
    from paper_rag.studio_db import is_fieldnotes_path, is_policy_path, normalize_relative_path

    if getattr(hit, "draft_basis", ""):
        return "working_draft"
    rel = normalize_relative_path(getattr(hit, "relative_path", ""))
    if is_policy_path(rel):
        return "policy"
    if is_fieldnotes_path(rel):
        return "fieldnotes"
    if getattr(hit, "review_version", ""):
        return "cleaned_transcript"
    if cleaned_keys:
        proj = normalize_nfc(getattr(hit, "project", ""))
        if (proj, rel) in cleaned_keys:
            return "cleaned_transcript"
    return "raw_transcript"


def primary_priority_weight(hit, priority_cfg, cleaned_keys=None):
    """Return the configured tie/boost multiplier for primary-KB hits (theory stays 1.0)."""
    if priority_cfg is None or not getattr(priority_cfg, "enabled", False):
        return 1.0
    tier = primary_source_tier(hit, cleaned_keys)
    if tier == "policy":
        return float(priority_cfg.policy_weight)
    if tier == "fieldnotes":
        return float(priority_cfg.fieldnotes_weight)
    if tier == "cleaned_transcript":
        return float(priority_cfg.cleaned_transcript_weight)
    if tier == "raw_transcript":
        return float(priority_cfg.raw_transcript_weight)
    return 1.0


def weighted_score(score, weight):
    """Apply a non-negative priority multiplier without inverting negative scores."""
    if score is None:
        return 0.0
    val = float(score)
    w = float(weight)
    if w == 1.0:
        return val
    if val >= 0.0:
        return val * w
    return val / w if w > 0.0 else val


def _vector_scale(hits, mode):
    return mode == "semantic" or all(
        h.bm25_rank is None and h.vector_score is not None for h in hits
    )


def _recall_key(hit, vector_scale, priority_cfg, cleaned_keys):
    base = hit.vector_score if vector_scale and hit.vector_score is not None else hit.score
    weighted = weighted_score(base, primary_priority_weight(hit, priority_cfg, cleaned_keys))
    return -weighted, -base, -hit.score


def prefer_identifier(hits):
    """Keep one unambiguous record-number match without fabricating model scores."""
    matches = [i for i, h in enumerate(hits) if getattr(h, "identifier_match", False)]
    if len(matches) == 1 and matches[0]:
        hits.insert(0, hits.pop(matches[0]))
    return hits


def rank_primary_hits(hits, priority_cfg=None, cleaned_keys=None, *, mode: str = "hybrid"):
    """Sort non-reranked hits with primary-source four-tier priority weighting."""
    if not hits or not getattr(priority_cfg, "enabled", False):
        return list(hits)
    vector = _vector_scale(hits, mode)
    ordered = sorted(hits, key=lambda h: (*_recall_key(h, vector, priority_cfg, cleaned_keys),
                                          h.doc_id, h.chunk_index))
    return prefer_identifier(ordered)


def merge_recall(theory, primary, top_k, mode, priority_cfg, cleaned_keys):
    """Interleave both lists without changing their within-library order or the public scores."""
    if not primary or not theory:
        return (primary or theory)[:top_k]
    if not getattr(priority_cfg, "enabled", False):
        return prefer_identifier(sorted([*theory, *primary], key=lambda h: -h.score))[:top_k]
    # A hybrid search can be vector-only in one library. Compare heads on a common scale.
    vector = _vector_scale([*theory, *primary], mode)

    def key(hit):
        return _recall_key(hit, vector, priority_cfg, cleaned_keys)

    result = []
    i = j = 0
    while i < len(theory) and j < len(primary) and len(result) < top_k:
        if key(theory[i]) <= key(primary[j]):
            result.append(theory[i])
            i += 1
        else:
            result.append(primary[j])
            j += 1
    return prefer_identifier(result + theory[i:] + primary[j:])[:top_k]


def combine(pools, top_k, *, priority_cfg=None, cleaned_keys=None):
    """Match the original per-library tie breaking before comparing the two sets."""
    def _w(hit):
        return primary_priority_weight(hit, priority_cfg, cleaned_keys)

    ranked = []
    for kb in ("theory", "primary"):
        pool = pools.get(kb, [])
        pool.sort(
            key=lambda h: (
                -weighted_score(h.rerank_score, _w(h)),
                -weighted_score(h.score, _w(h)),
                h.doc_id,
                h.chunk_index,
            )
        )
        ranked.extend(pool)
    ranked.sort(key=lambda h: -weighted_score(h.rerank_score, _w(h)))
    return prefer_identifier(ranked)[:top_k]


# One additional native batch per library, only for weak results.
FOCUS_LIMIT = BATCH_SIZE
FOCUS_POOL = 50 + FOCUS_LIMIT
MAX_TERM_HITS = 128
FOCUS_CUTOFF = 0.50


def query_parts(query):
    """Return short alternative views, not generated answers or expanded keywords."""
    import re
    import jieba

    plain = query.strip(" ?!。？！\n")
    words = [w for w in jieba.lcut(plain) if len(w) > 1 and w.isalnum()]
    terms = list(dict.fromkeys(words))[:12]
    english = re.findall("[A-Za-z0-9]+", plain)
    if len(english) >= 8 and not re.search("[\u4e00-\u9fff]", plain):
        parts = [" ".join(english[:6]), " ".join(english[-6:])]
    elif len(words) >= 5:
        clauses = [s.strip() for s in re.split(r"[，。？！：、；,;?!\n:]+", plain) if len(s.strip()) >= 5]
        parts = [" ".join(words[-3:]), clauses[-1] if len(clauses) > 1 else " ".join(words[:3])]
    else:
        parts = []
    return terms, list(dict.fromkeys(p for p in parts if p != plain and len(p) <= 160))


def passage_key(hit):
    # Raw and corrected indexes can reuse row IDs. The corrected index also
    # contains overlapping chunks for a single turn.
    return (hit.kb, hit.project, hit.relative_path, hit.review_version,
            hit.segment_id if hit.review_version else hit.chunk_index)


class Focus:
    """Merge alternative views only after both stores apply the edition and scope filters."""

    def __init__(self, terms, vectors):
        self.terms = terms
        self.vectors = vectors
        self.groups = {}
        self.counts = {}

    def collect(self, key, count, entries):
        self.counts[key] = self.counts.get(key, 0) + count
        self.groups.setdefault(key, []).extend(entries)

    def choose(self, previous):
        seen = {passage_key(h) for h in previous}
        result = []

        def take(group):
            for _, hit in sorted(self.groups.get(group, ()), key=lambda pair: -pair[0]):
                key = passage_key(hit)
                if key in seen:
                    continue
                seen.add(key)
                result.append(hit)
                break

        # Give distinct, selective terms a chance. A term alone can never
        # promote a result: all proposals still face the full original query.
        for term in sorted(self.terms, key=lambda t: self.counts.get(t, 0)):
            if 0 < self.counts.get(term, 0) <= MAX_TERM_HITS:
                take(term)
            if len(result) == FOCUS_LIMIT:
                return result
        while len(result) < FOCUS_LIMIT:
            prior = len(result)
            for i in range(len(self.vectors)):
                take(i)
                if len(result) == FOCUS_LIMIT:
                    return result
            if len(result) == prior:
                break
        return result


def recall_focus(search, query, vector, mode, previous, encode, check, **filters):
    """Run through the original scoped store. Never bypass ReviewIndex to fill the tail."""
    if filters.get("exact_phrase") or mode not in ("hybrid", "semantic"):
        return []
    terms, parts = query_parts(query)
    if mode != "hybrid":
        terms = []
    if not parts and len(terms) < 2:
        return []
    vectors = []
    for part in parts:
        check()
        vectors.append(0.4 * vector + 0.6 * encode(part))
    check()
    focus = Focus(terms, vectors)
    search(query=query, mode="semantic", query_vec=vector, focus=focus, **filters)
    return focus.choose(previous)


def finish_weak(ranked, focused, top_k, mode, *, priority_cfg=None, cleaned_keys=None,
                evidence_query="", stats=None):
    """Conservative promotion. Keep the original query's best evidence protected."""
    def _w(hit):
        return primary_priority_weight(hit, priority_cfg, cleaned_keys)

    if mode == "semantic" and ranked[0].rerank_score < 0.05:
        # Near-zero cross-encoder scores are noisy. Preserve the original
        # vector ranking as a prior instead of deciding by tiny score gaps.
        ranked.sort(key=lambda h: -weighted_score(h.rerank_score * h.score, _w(h)))
    if focused:
        # A single promotion across both libraries. Require a clear lead
        # over the cutoff, including when the base scores are almost zero.
        best = max(focused, key=lambda h: weighted_score(h.rerank_score, _w(h)))
        floor = ranked[top_k - 1].rerank_score if len(ranked) >= top_k else 0
        if best.rerank_score > max(0.025, 2 * floor, 0.15 * ranked[0].rerank_score):
            best_score = weighted_score(best.rerank_score, _w(best))
            pos = next(
                (i for i, h in enumerate(ranked) if weighted_score(h.rerank_score, _w(h)) < best_score),
                len(ranked),
            )
            ranked.insert(pos, best)
    return evidence_order.prefer_evidence(evidence_query, prefer_identifier(ranked), stats)[:top_k]
