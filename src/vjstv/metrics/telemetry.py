"""Bounded, content-free aggregates for the Unix inference broker."""
from __future__ import annotations

from collections import Counter, deque
from math import ceil, isfinite
from threading import Lock
from time import monotonic

_SERIES = ("queue_wait_ms", "service_ms", "load_ms", "first_token_ms", "worker_cpu_ms",
           "peak_worker_rss_bytes", "peak_process_tree_rss_bytes", "peak_device_bytes", "input_tokens", "output_tokens",
           "decode_tokens_per_second")
_OUTCOMES = frozenset({"completed", "health", "cancelled", "timeout", "queue_saturated", "disabled",
    "model_unavailable", "invalid_input", "invalid_output", "input_budget", "context_budget", "output_budget",
    "purpose_denied", "capability_unavailable", "out_of_memory", "model_load_failed", "runtime_error", "worker_failed"})


def distribution(samples):
    ordered = sorted(samples)
    if not ordered:
        return None
    n = len(ordered)
    return {"samples": n, "p50": ordered[ceil(n * .5) - 1], "p95": ordered[ceil(n * .95) - 1], "max": ordered[-1]}


def _safe(value):
    return type(value) in (float, int) and 0 <= value <= 2**53 and isfinite(value)


class BrokerMetrics:
    """One fixed-size time series per metric and one counter per known outcome."""

    def __init__(self, *, clock=monotonic):
        self._clock = clock
        self._lock = Lock()
        self._since = self._last = clock()
        self._active_time = self._queue_area = 0.0
        self._accepted = self._pending = self._active = self._queue_peak = self._connections_peak = 0
        self._outcomes = Counter()
        self._data = {key: deque(maxlen=4096) for key in _SERIES}
        self._totals = Counter()

    def _time(self):
        now = self._clock()
        elapsed = max(0, now - self._last)
        self._active_time += self._active * elapsed
        self._queue_area += max(0, self._pending + self._active - 1) * elapsed
        self._last = now
        return now

    def accepted(self):
        with self._lock:
            self._time()
            self._accepted += 1
            self._pending += 1
            connections = self._pending + self._active
            self._queue_peak = max(self._queue_peak, connections - 1)
            self._connections_peak = max(self._connections_peak, connections)

    def started(self):
        with self._lock:
            self._time()
            self._pending -= 1
            self._active += 1

    def rejected(self, outcome, *, accepted=False):
        with self._lock:
            self._time()
            if accepted:
                self._pending -= 1
            self._count(outcome)

    def _count(self, outcome):
        self._outcomes[outcome if outcome in _OUTCOMES else "runtime_error"] += 1

    def finished(self, outcome, queue_wait_ms, service_ms, worker):
        with self._lock:
            self._time()
            self._active -= 1
            self._count(outcome)
            self._data["queue_wait_ms"].append(queue_wait_ms)
            self._data["service_ms"].append(service_ms)
            for key, series in self._data.items():
                value = worker.get(key)
                if _safe(value):
                    series.append(value)
                    if key in ("worker_cpu_ms", "input_tokens", "output_tokens"):
                        self._totals[key] += value

    def snapshot(self):
        with self._lock:
            elapsed = max(0, self._time() - self._since)
            return {"schema_version":"1", "window_seconds":elapsed, "accepted":self._accepted,
                    "pending_dispatch":self._pending, "active":self._active,
                    "queue_depth":max(0, self._pending + self._active - 1), "peak_queue_depth":self._queue_peak,
                    "peak_connections":self._connections_peak,
                    "worker_slot_utilization":self._active_time / elapsed if elapsed else None,
                    "mean_queue_depth":self._queue_area / elapsed if elapsed else None,
                    "outcomes":dict(self._outcomes), "totals":dict(self._totals),
                    "metrics":{key:distribution(data) for key,data in self._data.items()}}
