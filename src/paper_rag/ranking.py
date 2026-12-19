"""Bounded, local scoring of fresh retrieval candidates."""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict

from paper_rag.store import tokenize_for_fts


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


def _passage(text, needles, words, width=320):
    """Pick a window around the phrase or the densest cluster of search terms."""
    if len(text) <= width:
        return text
    lower = text.lower()
    for needle in needles:
        pos = lower.find(needle)
        if pos >= 0:
            if len(needle) >= width:
                return text
            start = min(len(text)-width, max(0, pos - (width-len(needle))//2))
            return text[start:start+width]
    # Do not discard semantic evidence if there is no reliable lexical anchor.
    if not words:
        return text
    positions = set()
    for word in words:
        pos = lower.find(word)
        while pos >= 0 and len(positions) < 96:
            positions.add(max(0, min(pos-width//2, len(text)-width)))
            pos = lower.find(word, pos + len(word))
    best, start = (0, 0), 0
    for pos in sorted(positions):
        window = lower[pos:pos+width]
        # On equal coverage avoid cutting a sentence off immediately after
        # the last matching term. Prefer terms near the middle of the passage.
        centre = window[width//4:3*width//4]
        score = (sum(len(w) for w in words if w in window),
                 sum(len(w) for w in words if w in centre))
        if score > best:
            start, best = pos, score
    return text[start:start+width] if best[0] >= 4 else text


def choose(query, hits, top_k, exact_phrase=None, mode="hybrid"):
    """Preserve the leading recall results, phrase hits and strong evidence from either KB."""
    needles = [s.strip().lower() for s in (exact_phrase, query) if s and s.strip()]
    words = list(dict.fromkeys(t for t in tokenize_for_fts(query).split() if len(t) >= 2))[:24]
    pools = {}
    for hit in hits:
        pools.setdefault(hit.kb, []).append(hit)
    # The stores have independent lexical statistics. Avoid crowding out either one.
    many = len(pools) > 1
    strong = sum(any(n in h.content.lower() for n in needles) for h in hits[:top_k])
    tight = strong >= max(1, top_k // 3)
    budget = max(12, top_k + (top_k//2 if tight else top_k))
    if many:
        budget = max(budget, top_k * 2 + (0 if tight else 4))
    budget = min(len(hits), budget, 100 if many else 50)
    if budget == len(hits):
        chosen = hits
    else:
        # Reserve lexical matches outside the head as well as the semantic leaders.
        protected = {id(h) for pool in pools.values() for h in pool[:max(1, top_k//2)]}
        protected.update(id(h) for h in hits[:top_k])
        def priority(hit):
            content = hit.content.lower()
            literal = int(any(n in content for n in needles))
            coverage = sum(len(w) for w in words if w in content)
            return (id(hit) in protected, literal, min(coverage, 20) if mode != "semantic" else 0, hit.score)
        selected = {id(h) for h in sorted(hits, key=priority, reverse=True)[:budget]}
        chosen = [h for h in hits if id(h) in selected]
    # Merging both stores already removes a larger fraction of candidates.
    # Retain more cross-sentence context when comparing the two collections.
    width = 560 if many else 320
    return [(h, _passage(h.content, needles, words, width)) for h in chosen]
