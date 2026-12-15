"""Bounded host-only observations. Arrival order alone is not causal proof."""

from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from threading import Lock


def _key(value):
    return (type(value) is str and 0 < len(value) <= 256 or
            type(value) is int and value.bit_length() <= 64)


@dataclass(frozen=True, slots=True)
class CausalStep:
    turn_id: str | int
    logic_timestamp: int | str | None
    scope_id: str
    stage: str
    summary: str
    epistemic_source: str | None = None


class CausalTracer:
    def __init__(self, max_subjects=256, max_steps=64):
        if not all(type(n) is int and 1 <= n <= 4096 for n in (max_subjects, max_steps)):
            raise ValueError('invalid trace capacity')
        self._subjects = OrderedDict()
        self._capacity, self._depth = max_subjects, max_steps
        self._lock = Lock()

    def record(self, scope_id, subject_key, step):
        if not (_key(scope_id) and _key(subject_key) and type(step) is CausalStep and
                _key(step.scope_id) and step.scope_id == scope_id and _key(step.turn_id) and
                (step.logic_timestamp is None or _key(step.logic_timestamp)) and
                type(step.stage) is str and _key(step.stage) and type(step.summary) is str and
                (step.epistemic_source is None or type(step.epistemic_source) is str)):
            return False
        key = scope_id, subject_key
        entry = replace(step, summary=step.summary[:512],
                        epistemic_source=step.epistemic_source and step.epistemic_source[:64])
        with self._lock:
            chain = self._subjects.pop(key, None)
            if chain is None:
                chain = deque(maxlen=self._depth)
            chain.append(entry)
            self._subjects[key] = chain
            if len(self._subjects) > self._capacity:
                self._subjects.popitem(last=False)
        return True

    def get_chain(self, scope_id, subject_key):
        if not (_key(scope_id) and _key(subject_key)):
            return ()
        with self._lock:
            return tuple(self._subjects.get((scope_id, subject_key), ()))

    def clear(self):
        with self._lock:
            self._subjects.clear()
