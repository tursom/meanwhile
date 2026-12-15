"""Request-private witnesses for full re-evaluation, never a submission capability."""

from dataclasses import dataclass, field
from hashlib import sha256
import json

from pydantic import BaseModel, RootModel


class InconsistentTrial(Exception):
    """Only the trusted caller sees the classification, never evidence or IDs."""

    def __init__(self, reason='replan'):
        self.reason = reason
        super().__init__(reason)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()


def digest(value):
    # Python equality would accept True in place of 1.
    return sha256(_encode(value)).digest()


@dataclass(frozen=True, slots=True, repr=False)
class Witness:
    producer: str
    key: tuple[str, ...]
    result: bytes
    dependencies: bytes = field(compare=False)


@dataclass(frozen=True, slots=True, repr=False)
class TrialReceipt:
    baseline: bytes
    boundary: bytes
    replies: frozenset[tuple[str, bytes]]
    questions: frozenset[str]
    exact: frozenset[Witness]
    additions: frozenset[Witness]
    clock_only: bool

    def verify(self, final):
        if self.baseline != final.baseline:
            raise InconsistentTrial('stale')
        if final.clock_only or final.questions:
            raise InconsistentTrial('unverifiable')
        if self.boundary != final.boundary:
            raise InconsistentTrial()
        if not self.replies <= final.replies or {k for k, _ in final.replies - self.replies} != self.questions:
            raise InconsistentTrial('invalid')
        # A clock probe has no action or projection results yet. In a full probe
        # both executions must have reproduced the entire fixed producer set.
        if not self.clock_only and self.exact != final.exact:
            raise InconsistentTrial()
        if not self.additions <= final.additions:
            raise InconsistentTrial()


def _assignments(patch, path=()):
    """Follow state.patch: maps merge, tagged edits and arrays are atomic."""
    if isinstance(patch, RootModel):
        for k, v in patch.root.items():
            yield (*path, k), v
    elif isinstance(patch, dict):
        for k, v in patch.items():
            yield from _assignments(v, (*path, k))
    else:
        yield path, patch


class Recorder:
    """One bounded trace per dry run. Dependencies describe reads, not equality.

    All producers run again on the same baseline. There is no incremental reuse
    of results based on an incomplete read set.
    """

    def __init__(self, baseline, *, replace_field=None, max_records=8192, max_bytes=2 * 1024 * 1024):
        self.baseline = digest(baseline)
        self._replace_field = replace_field
        self._remaining = max_bytes
        self._limit = max_records
        self._seen = set()
        self._exact = set()
        self._additions = set()
        self._phases = []
        self._effects = 0

    def _put(self, dest, producer, key, result, dependencies):
        path = (key,) if isinstance(key, str) else tuple(key)
        identity = producer, path
        if (len(self._seen) >= self._limit or not all(isinstance(k, str) for k in path)
                or identity in self._seen):
            raise InconsistentTrial('unverifiable')
        encoded, trace = _encode(result), _encode(dependencies)
        self._remaining -= len(_encode(identity)) + len(encoded) + len(trace)
        if self._remaining < 0:
            raise InconsistentTrial('unverifiable')
        self._seen.add(identity)
        dest.add(Witness(producer, path, sha256(encoded).digest(), trace))

    def record(self, phase, key, result, *, dependencies=()):
        self._put(self._exact, phase, key, result, dependencies)

    def observe(self, key, result, *, dependencies=()):
        self._put(self._additions, 'observation', key, result, dependencies)

    def settled(self, phase, turn):
        """Record effects at the operator that produced them, not the final diff."""
        self._phases.append(phase)
        if phase == 'endpoint' and self._replace_field != 'changes':
            for path, value in _assignments(turn.request.changes):
                if isinstance(value, BaseModel):
                    value = value.model_dump(mode='json', exclude_unset=True)
                self._put(self._additions, 'edit', path, value, ())
        effects = turn.effects[self._effects:]
        self._effects = len(turn.effects)
        if effects:
            self.record('effects', phase, effects)
        if phase in ('elapsed', 'dispatch', 'resources', 'statuses'):
            self.record('writes', phase, sorted(turn.computed))
        if phase == 'statuses' and 'author' in turn.state:
            author = turn.state['author']
            self.record('statuses', 'settled', [author['statuses'], author['rules']])

    def finish(self, draft, report, *, clock_only=False):
        director = report.get('director', {})
        replies = (draft.get('simulation') or {}).get('director_replies', {})
        questions = [q['task_id'] for q in director.get('requests', ())]
        if len(set(questions)) != len(questions) or replies.keys() & set(questions):
            raise InconsistentTrial('invalid')
        status = report.get('status')
        boundary = digest([draft['input'], draft.get('minutes'), draft.get('advance'),
                           'dry_run_ok' if status == 'settled' else status,
                           report.get('target_time', report.get('requested_until')),
                           report.get('actual_end_time', report.get('actual_until')),
                           report.get('executed', []), report.get('reason')])
        if not clock_only:
            if not self._phases:
                raise InconsistentTrial('unverifiable')
            self.record('turn', 'phases', self._phases)
            # Only changes is a recursive patch. Other operations outside the
            # editing contract must be planned before making observations.
            fields = ('input', 'minutes', 'advance', 'narration', 'actions', 'changes', 'simulation', self._replace_field)
            self.record('turn', 'operations', {k: v for k, v in draft.items() if k not in fields})
            extra = {k: v for k, v in (draft.get('simulation') or {}).items() if k != 'director_replies'}
            self.record('turn', 'simulation', extra)
        return TrialReceipt(self.baseline, boundary, frozenset((k, digest(v)) for k, v in replies.items()),
                            frozenset(questions), frozenset(self._exact), frozenset(self._additions), clock_only)
