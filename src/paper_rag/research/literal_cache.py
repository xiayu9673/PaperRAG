"""Process-local parsed text and literal offsets. Never cache an authorization.

Each engine owns its cache. Values are immutable after insertion, no file
handles or database references, no persistent data or clear-text query keys.
Every hit is checked against the current catalog and source before delivery.
"""

from __future__ import annotations

import sys
import threading
import time
from array import array
from collections import OrderedDict


class MemoryWindow:
    """An approximate memory ceiling and a hard entry count, with lazy expiry."""

    def __init__(self, limit, *, entries=4096, lifetime=300):
        self.limit = limit
        self.entries = entries
        self.lifetime = lifetime
        self._lock = threading.Lock()
        self._items = OrderedDict()
        self.used = 0

    def clear(self):
        with self._lock:
            self._items.clear()
            self.used = 0

    def _expire(self, now):
        while self._items and (
            len(self._items) > self.entries
            or self.used > self.limit
            or next(iter(self._items.values()))[0] <= now
        ):
            self.used -= self._items.popitem(last=False)[1][1]

    def get(self, key):
        with self._lock:
            now = time.monotonic()
            self._expire(now)
            record = self._items.pop(key, None)
            if record is None:
                return None
            _, size, payload = record
            self._items[key] = (now + self.lifetime, size, payload)
            return payload

    def put(self, key, payload, size):
        cost = size + 512  # keys, LRU links, record metadata
        if cost > self.limit:
            return False
        with self._lock:
            now = time.monotonic()
            old = self._items.pop(key, None)
            if old:
                self.used -= old[1]
            self._items[key] = (now + self.lifetime, cost, payload)
            self.used += cost
            self._expire(now)
            return key in self._items


class LiteralCache:
    def __init__(self):
        self.parsed = MemoryWindow(40 << 20)
        self.offsets = MemoryWindow(8 << 20, entries=8192)

    def clear(self):
        self.parsed.clear()
        self.offsets.clear()


def parsed_cost(bodies, gaps, unknown):
    """Bound the list and string layout as well as the visible characters."""
    size = sys.getsizeof(bodies) + 40 * len(gaps)
    seen = set()
    for body in bodies:
        size += 512 + sys.getsizeof(body.text) + 40 * len(body.starts)
        if hasattr(body, "raw"):
            size += 216 * len(body.pages)
            if id(body.raw) not in seen:
                size += sys.getsizeof(body.raw.text) + 40 * len(body.raw.starts)
                seen.add(id(body.raw))
        elif body.meta:
            size += sum(sys.getsizeof(v) for v in body.meta.values())
        size += 40 * len(getattr(body, "supplements", ()))
    return size + sum(160 + sum(sys.getsizeof(v) for v in row) for row in unknown)


def occurrences(bodies, needle, normalized, matcher, memo, key):
    """Bound storage even for millions of overlapping single-character matches."""
    packed = array("I") if memo else None
    for i, body in enumerate(bodies):
        for start, end in matcher(body.text, needle, normalized):
            if packed is not None:
                if len(packed) >= 192_000 or max(i, end) > 0xFFFFFFFF:
                    packed = None
                else:
                    packed.extend((i, start, end))
            yield body, start, end
    if packed is not None:
        memo.put(key, packed, sys.getsizeof(packed))
