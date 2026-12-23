"""Per-job counters. Never keep event bodies, account data or identifiers."""
from __future__ import annotations

import threading


MAX_TOKENS = (1 << 53) - 1


def _count(value):
    return type(value) is int and 0 <= value <= MAX_TOKENS


class Usage:
    """Each short-lived thread reports cumulative totals, even across turns."""

    def __init__(self, model=None, rates=None):
        self._model = model
        self._rates = rates or {}
        self._other = {}
        self._units = 0
        self._budget_time = -1
        self.on_change = None
        self._lock = threading.Lock()
        self._totals = {}
        self._missing = set()
        self._images = 0
        self._budget = None

    def budget(self, units, started=0):
        if _count(units):
            with self._lock:
                if started >= self._budget_time:
                    self._budget_time = started
                    self._budget = units

    def exhausted(self):
        with self._lock:
            return self._budget is not None and self._units >= self._budget

    def begin(self, thread=None):
        # Use a local handle, independent of CLI-supplied ids. Reusing the
        # same thread for a correction must not bill its earlier turns twice.
        if thread is None:
            thread = object()
        with self._lock:
            self._totals.setdefault(thread, 0)
            self._missing.add(thread)
        return thread

    def record(self, thread, tokens, model=None):
        with self._lock:
            if not _count(tokens) or tokens < self._totals[thread]:
                self._missing.add(thread)
                return
            delta = tokens - self._totals[thread]
            model = model or self._model
            if self._rates:
                if model not in self._rates:
                    self._missing.add(thread)
                    raise ValueError("Unpriced model")
                if delta and model != self._model:
                    self._other[model] = self._other.get(model, 0) + delta
            self._units += delta * self._rates.get(model, 1)
            self._totals[thread] = tokens
            self._missing.discard(thread)
        if delta and self.on_change:
            self.on_change()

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
                    "complete": not self._missing and _count(total), "images": self._images,
                    **({"other_models": self._other.copy()} if self._other and _count(total) else {})}
