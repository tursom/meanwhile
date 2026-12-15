"""Disposable, host-only diagnostics. No graph, save, or replay dependencies."""

from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from threading import Lock, get_ident
import time

from .shadow import ShadowPlanner, ShadowResult, _ms
from .trace import CausalTracer, _key


class IncrementalCostEstimator:
    """Advisory only. A window is a read opportunity, not a database write."""

    def __init__(self, window_size=64, max_slots=256):
        if not all(type(n) is int and 1 <= n <= 4096 for n in (window_size, max_slots)):
            raise ValueError('invalid estimator capacity')
        self._size, self._capacity = window_size, max_slots
        self._history = OrderedDict()
        self._lock = Lock()

    def record_outcome(self, query_slot, invalidated):
        if not _key(query_slot) or type(invalidated) is not bool:
            raise ValueError('invalid observation')
        with self._lock:
            history = self._history.pop(query_slot, None)
            if history is None:
                history = deque(maxlen=self._size)
            history.append(invalidated)
            self._history[query_slot] = history
            if len(self._history) > self._capacity:
                self._history.popitem(last=False)

    def invalidation_rate(self, query_slot):
        with self._lock:
            history = self._history.get(query_slot)
            return sum(history) / len(history) if history else None

    def choose_strategy(self, query_slot, *, full_recompute_cost, maintenance_cost,
                        is_low_frequency_read=False):
        if not all(_ms(v) for v in (full_recompute_cost, maintenance_cost)):
            raise ValueError('invalid cost')
        if not full_recompute_cost:
            return 'BYPASS_CACHE', None
        if is_low_frequency_read:
            return 'LAZY', None
        rate = self.invalidation_rate(query_slot)
        if rate is None:
            return 'FULL_RECOMPUTE', None
        ratio = maintenance_cost / full_recompute_cost + rate
        return ('INCREMENTAL' if ratio < 1 else 'FULL_RECOMPUTE'), ratio


@dataclass(frozen=True, slots=True)
class BarrierTimingSample:
    task_id: str
    scope_id: str
    queue_ms: float | None
    worker_exec_ms: float | None
    was_blocking_turn: bool


@dataclass(slots=True)
class TurnTelemetryRecord:
    turn_id: str | int
    total_turn_ms: float | None = None
    main_narrative_ms: float | None = None
    baseline_ms: float | None = None
    scope_conservative_hits: int | None = None
    total_witness_lookups: int | None = None
    dirty_fanout_nodes: int | None = None
    active_graph_nodes: int | None = None
    historical_graph_nodes: int | None = None
    sync_blocked_ms: float = 0.0
    isolated_calls: int = 0
    total_commit_count: int | None = None
    full_commit_count: int | None = None
    total_cpu_ms: float | None = None
    barrier_samples: deque = field(default_factory=lambda: deque(maxlen=128))
    shadow: ShadowResult = field(default_factory=lambda: ShadowResult('uncollected'))
    mode: str = 'commit'
    baseline_kind: str = 'unknown'
    required_work: tuple = ()
    candidate_count: int | None = None
    rejection_codes: tuple = ()
    estimated_cost: float | None = None
    recommended_path: str = 'unknown'
    actual_path: str = 'unknown'
    fallback_reason: str = 'unknown'
    complete: bool = False
    failed: bool = False
    _start: tuple | None = field(default=None, init=False, repr=False)

    @property
    def user_perceived_extra_ms(self):
        # Requires an end-to-end baseline including narration and normal settlement.
        if self.total_turn_ms is None or self.baseline_ms is None:
            return None
        return max(0, self.total_turn_ms - self.baseline_ms)


def _snapshot(turn):
    row = replace(turn)
    if not (_key(row.turn_id) and type(row.mode) is str and row.mode in ('read', 'preview', 'commit')
            and type(row.complete) is bool and type(row.failed) is bool):
        raise ValueError('invalid turn')
    for value in (row.isolated_calls, row.total_commit_count, row.full_commit_count, row.candidate_count,
                  row.scope_conservative_hits, row.total_witness_lookups, row.dirty_fanout_nodes,
                  row.active_graph_nodes, row.historical_graph_nodes):
        if value is not None and not (type(value) is int and _ms(value)):
            raise ValueError('invalid count')
    for n, d in ((row.scope_conservative_hits, row.total_witness_lookups),
                 (row.full_commit_count, row.total_commit_count)):
        if n is not None and (d is None or n > d):
            raise ValueError('inconsistent counters')
    for value in (row.baseline_kind, row.recommended_path, row.actual_path, row.fallback_reason):
        if type(value) is not str or not _key(value):
            raise ValueError('invalid path label')
    for codes in (row.required_work, row.rejection_codes):
        if type(codes) is not tuple or len(codes) > 32 or not all(type(c) is str and _key(c) for c in codes):
            raise ValueError('invalid plan labels')
    s = row.shadow
    if type(s) is not ShadowResult or type(s.status) is not str or not _key(s.status):
        raise ValueError('invalid shadow result')
    if type(row.barrier_samples) is not deque or len(row.barrier_samples) > 128:
        raise ValueError('invalid barrier history')
    row.barrier_samples = deque(row.barrier_samples, maxlen=128)
    for b in row.barrier_samples:
        if not (type(b) is BarrierTimingSample and _key(b.task_id) and _key(b.scope_id) and
                type(b.was_blocking_turn) is bool):
            raise ValueError('invalid barrier')
    times = [row.total_turn_ms, row.main_narrative_ms, row.baseline_ms,
             row.sync_blocked_ms, row.total_cpu_ms, row.estimated_cost,
             s.cpu_ms, s.latency_ms, s.reference_ms, s.actual_ms]
    for b in row.barrier_samples:
        times.extend((b.queue_ms, b.worker_exec_ms))
    if not all(v is None or _ms(v) for v in times):
        raise ValueError('invalid timing')
    return row


class RuntimeTelemetryStore:
    """One per authorized host context. Only finished turns occupy history."""

    def __init__(self, max_turns=256, *, shadow=None):
        if type(max_turns) is not int or not 1 <= max_turns <= 4096:
            raise ValueError('invalid history capacity')
        self._history = deque(maxlen=max_turns)
        self._lock = Lock()
        self.tracer = CausalTracer()
        self.cost_estimator = IncrementalCostEstimator()
        self.shadow = ShadowPlanner() if shadow is None else shadow
        self.dropped = 0

    def start_turn(self, turn_id):
        turn = TurnTelemetryRecord(turn_id)
        try:
            turn._start = (get_ident(), time.thread_time_ns())
        except Exception:
            turn._start = (None, None)
        return turn

    def finish_turn(self, turn):
        with self._lock:
            try:
                if type(turn) is not TurnTelemetryRecord or turn._start is None:
                    return False
                thread, start = turn._start
                turn._start = None
                if thread == get_ident() and turn.total_cpu_ms is None:
                    turn.total_cpu_ms = (time.thread_time_ns() - start) / 1e6
                row = _snapshot(turn)
                self.shadow.observe_cpu(row.shadow.cpu_ms, row.total_cpu_ms)
                self._history.append(row)
                return True
            except Exception:
                self.dropped += 1
                return False

    def snapshot(self):
        with self._lock:
            return tuple(replace(t, barrier_samples=t.barrier_samples.copy()) for t in self._history)

    def summary(self):
        from .explain import summarize
        return summarize(self)
