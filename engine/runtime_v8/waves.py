"""Synchronous L2 waves. Only frozen envelopes cross the worker boundary."""

from contextlib import suppress
from time import monotonic

from .host import Host
from .tasks import BarrierPending, conflicts


class Waves:
    def __init__(self, runtime, host, snapshot, turn):
        self.runtime, self.host, self.snapshot = runtime, host, snapshot
        self.turn = turn
        self.limit = min(runtime._window, host.batch_limit) if isinstance(host, Host) else runtime._window
        self.queue = []
        self.settled = []

    def before_access(self, scope, *, reads=(), writes=()):
        if any(conflicts(r, scope, reads=reads, writes=writes) for r, _ in self.queue):
            self.flush()

    def add(self, record, local):
        self.before_access(record['scope'], reads=record['reads'], writes=record['writes'])
        self.queue.append((record, local))
        if len(self.queue) >= self.limit:
            self.flush()

    def _infer(self, envelopes):
        timings = []
        start = monotonic()
        try:
            if self.turn is not None and isinstance(self.host, Host):
                return self.host.infer_batch(envelopes, timings=timings)
            batch = getattr(self.host, 'infer_batch', None)
            if batch is not None:
                return batch(envelopes)
            # Older synchronous adapters have no worker pool.
            return [self.host.infer(env) for env in envelopes]
        finally:
            if self.turn is not None:
                with suppress(Exception):
                    self.turn.sync_blocked_ms += (monotonic() - start) * 1000
                    self.turn.isolated_calls += len(envelopes)
                    from runtime.telemetry import BarrierTimingSample
                    for i, (record, _) in enumerate(self.queue):
                        timing = timings[i] if i < len(timings) else {}
                        self.turn.barrier_samples.append(BarrierTimingSample(
                            record['task'], record['scope'], timing.get('queue_ms'),
                            timing.get('worker_exec_ms'), True))

    def flush(self):
        if not self.queue:
            return
        rt = self.runtime
        if rt.store._db.in_transaction:
            raise RuntimeError('cannot run inference in a database transaction')
        envelopes = []
        try:
            for record, _ in self.queue:
                env = rt._issue(record, self.snapshot)
                if env is None:  # another dispatcher already owns this attempt
                    raise BarrierPending([record['id']])
                envelopes.append(env)
            answers = self._infer(envelopes)
            rows = []
            for (record, local), envelope, answer in zip(self.queue, envelopes, answers, strict=True):
                lease = rt._deliveries.accept(envelope['delivery_token'], rt.branch,
                                              self.snapshot['delivery_revision'], 'isolated')
                rows.append((lease, record, local, answer))
            for lease, record, local, answer in sorted(rows, key=lambda row: row[0].key):
                rt._resolve(record, lease, lease.normalize(answer), local, self.snapshot['execution'])
                self.settled.append(record)
        finally:
            for env in envelopes:
                rt._deliveries.cancel(env['delivery_token'])
            self.queue.clear()
