"""Compare already authorized frozen observations. Never invoke the reference path."""

from collections import deque
from dataclasses import dataclass
from threading import Lock
import time

from compiler_v8 import canonical


def _ms(value):
    return type(value) in (int, float) and 0 <= value <= 2**53


@dataclass(frozen=True, slots=True)
class ShadowResult:
    status: str
    cpu_ms: float | None = 0
    latency_ms: float | None = 0
    actual_ms: float | None = None
    reference_ms: float | None = None

    @property
    def estimated_savings_ms(self):
        if self.status == 'match' and _ms(self.reference_ms) and _ms(self.actual_ms):
            return self.reference_ms - self.actual_ms
        return None


class ShadowPlanner:
    """A rolling CPU gate. Every finished turn ages the window, even while paused."""

    def __init__(self, *, max_cpu_ratio=0.05, window_size=32, sample_every=1):
        if not (_ms(max_cpu_ratio) and max_cpu_ratio <= 1 and
                type(window_size) is int and 1 <= window_size <= 4096 and
                type(sample_every) is int and 0 <= sample_every <= 2**31):
            raise ValueError('invalid shadow budget')
        self._limit, self._every = max_cpu_ratio, sample_every
        self._window = deque(maxlen=window_size)
        self._index = 0
        self._lock = Lock()

    def observe_cpu(self, shadow_ms, total_ms):
        with self._lock:
            self._window.append((shadow_ms, total_ms) if _ms(shadow_ms) and _ms(total_ms)
                                and shadow_ms <= total_ms else (0, 0))

    def _sample(self):
        with self._lock:
            if not self._every or not self._limit:
                return 'disabled'
            index = self._index
            self._index = (index + 1) % self._every
            if index:
                return 'skipped'
            if sum(s for s, _ in self._window) > self._limit * sum(t for _, t in self._window):
                return 'over_budget'
        return None

    def compare(self, actual: bytes, reference: bytes, *, actual_ms=None, reference_ms=None):
        """Only canonical JSON bytes; retain neither inputs nor exception details."""
        try:
            skip = self._sample()
            if skip:
                return ShadowResult(skip)
            start, cpu = time.perf_counter_ns(), time.thread_time_ns()
            try:
                if type(actual) is not bytes or type(reference) is not bytes:
                    status = 'invalid'
                elif max(len(actual), len(reference)) > canonical.MAX_BYTES:
                    status = 'over_budget'
                elif any(canonical.canonical_bytes(canonical.loads(b)) != b for b in (actual, reference)):
                    status = 'invalid'
                else:
                    status = 'match' if actual == reference else 'mismatch'
            except Exception:
                status = 'invalid'
            return ShadowResult(status, (time.thread_time_ns() - cpu) / 1e6,
                                (time.perf_counter_ns() - start) / 1e6,
                                actual_ms if _ms(actual_ms) else None,
                                reference_ms if _ms(reference_ms) else None)
        except Exception:
            return ShadowResult('error', None, None)
