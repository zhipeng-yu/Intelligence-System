"""Per-job counters. Never keep event bodies, account data or identifiers."""
from __future__ import annotations

import threading


MAX_TOKENS = (1 << 53) - 1


def _count(value):
    return type(value) is int and 0 <= value <= MAX_TOKENS


class Usage:
    """Each short-lived thread reports cumulative totals, even across turns."""

    def __init__(self):
        self._lock = threading.Lock()
        self._totals = {}
        self._missing = set()
        self._images = 0
        self._budget = None

    def budget(self, tokens):
        if _count(tokens):
            with self._lock:
                self._budget = tokens

    def exhausted(self):
        with self._lock:
            return self._budget is not None and sum(self._totals.values()) >= self._budget

    def begin(self, thread=None):
        # Use a local handle, independent of CLI-supplied ids. Reusing the
        # same thread for a correction must not bill its earlier turns twice.
        if thread is None:
            thread = object()
        with self._lock:
            self._totals.setdefault(thread, 0)
            self._missing.add(thread)
        return thread

    def record(self, thread, tokens):
        with self._lock:
            if not _count(tokens) or tokens < self._totals[thread]:
                self._missing.add(thread)
                return
            self._totals[thread] = tokens
            self._missing.discard(thread)

    def native(self, thread, usage):
        if not isinstance(usage, dict):
            return
        # Cached inputs and reasoning outputs are already in their parents.
        raw = usage.get("total_tokens")
        if raw is None:
            incoming, outgoing = usage.get("input_tokens"), usage.get("output_tokens")
            if _count(incoming) and _count(outgoing):
                raw = incoming + outgoing
        self.record(thread, raw)

    def image(self):
        # A tool receipt is not a token count. Never infer image tokens from
        # pixels, wall-clock time or model name.
        with self._lock:
            self._images += 1

    def snapshot(self):
        with self._lock:
            total = sum(self._totals.values())
            return {"tokens": total if _count(total) else 0,
                    "complete": not self._missing and _count(total), "images": self._images}
