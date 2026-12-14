"""Target-local facts in story minutes. Recording time never orders valid time.

HARD asserts a comparison, NEGATIVE denies it, SOFT is non-binding. Only
the predicates below have semantics; neither names nor values are code.
"""
from collections.abc import Mapping
from dataclasses import dataclass
import re

from overlay import Overlay, thaw


class ConstraintViolation(ValueError):
    """Invalid constraint, contradictory history or incompatible termination."""


def _minute(value, name):
    if type(value) is not int or value < 0:
        raise ConstraintViolation(f'{name} must be a non-negative integer minute')
    return value


def _identifier(value, name):
    if type(value) is not str or not re.fullmatch(r'[\w][\w.:-]{0,255}', value):
        raise ConstraintViolation(f'invalid {name}')
    return value


@dataclass(frozen=True, slots=True)
class TimeSpan:
    """Nonempty [start, end); None is unbounded, never a sentinel minute."""

    start: int
    end: int | None = None

    def __post_init__(self):
        _minute(self.start, 'valid_from')
        if self.end is not None and _minute(self.end, 'valid_to') <= self.start:
            raise ConstraintViolation('valid_to must be after valid_from')

    @classmethod
    def point(cls, minute):
        return cls(minute, _minute(minute, 'valid_from') + 1)

    def overlaps(self, other):
        return ((self.end is None or other.start < self.end) and
                (other.end is None or self.start < other.end))

    def contains(self, minute):
        return self.start <= _minute(minute, 'minute') and (self.end is None or minute < self.end)


_REQUIRED = {'target_id', 'kind', 'granularity', 'predicate', 'op', 'value'}
_SPEC = _REQUIRED | {'type', 'valid_from', 'valid_to'}
_META = {'constraint_id', 'source_event_id', 'recorded_at'}
_BOOL = {'open', 'is_open', 'closed', 'is_closed', 'purchase', 'purchased',
         'exists', 'alive', 'present'}
_REF = {'location', 'owner'}


def _normalize(spec, *, valid_time=None):
    """add accepts event specs only; admission also accepts standalone facts."""
    if not isinstance(spec, Mapping) or not _REQUIRED <= spec.keys():
        raise ConstraintViolation('missing constraint fields')
    if valid_time is not None:
        if spec.get('type') != 'constraint' or spec.keys() - _SPEC:
            raise ConstraintViolation('invalid constraint spec')
    elif spec.get('type', 'constraint') != 'constraint' or spec.keys() - (_SPEC | _META):
        raise ConstraintViolation('invalid candidate fields')

    for key in ('target_id', 'constraint_id', 'source_event_id'):
        if key in spec:
            _identifier(spec[key], key)
    if 'recorded_at' in spec:
        _minute(spec['recorded_at'], 'recorded_at')
    if spec['kind'] not in ('HARD', 'NEGATIVE', 'SOFT'):
        raise ConstraintViolation('invalid kind')
    predicate, value = spec['predicate'], spec['value']
    if type(predicate) is not str:
        raise ConstraintViolation('invalid predicate')
    allowed = ('contains', 'not_contains') if predicate == 'menu' else ('eq', 'neq', 'ne', '==', '!=')
    if spec['op'] not in allowed:
        raise ConstraintViolation('invalid op')
    if predicate in ('menu', 'menu_contains'):
        if type(value) is not str or not value.strip() or len(value) > 160:
            raise ConstraintViolation('invalid product')
    elif predicate in _BOOL:
        if type(value) is not bool:
            raise ConstraintViolation(f'{predicate} requires a boolean')
    elif predicate == 'business_status':
        if value not in ('open', 'closed'):
            raise ConstraintViolation('business_status must be open or closed')
    elif predicate in _REF:
        _identifier(value, 'value')
    else:
        raise ConstraintViolation('unknown predicate')

    start = _minute(spec.get('valid_from', valid_time), 'valid_from')
    end = spec.get('valid_to')
    granularity = spec['granularity']
    if granularity == 'point':
        if end is None:
            end = start + 1
        if end != start + 1:
            raise ConstraintViolation('point must span one minute')
    elif granularity == 'interval':
        if end is None:
            raise ConstraintViolation('interval requires valid_to')
    elif granularity not in ('persistent', 'long_term'):
        raise ConstraintViolation('invalid granularity')
    elif end is not None:
        raise ConstraintViolation('use interval for a fixed end or close a persistent constraint')
    span = TimeSpan(start, end)
    return {**spec, 'type': 'constraint', 'valid_from': span.start, 'valid_to': span.end}


def _literals(record):
    """Reduce to (property, equal, value); a purchase entails an open shop.

    A *denied* purchase does not entail closure. Normalize booleans before
    comparing so that, for example, denying both truth values also conflicts.
    """
    name, value = record['predicate'], record['value']
    equal = (record['op'] in ('eq', '==', 'contains')) != (record['kind'] == 'NEGATIVE')
    if name in ('menu', 'menu_contains'):
        return (('menu:' + value, True, equal),)
    if name in _REF:
        return ((name, equal, value),)
    if name == 'business_status':
        name, value = 'open', value == 'open'
    elif name in ('closed', 'is_closed'):
        name, value = 'open', not value
    elif name == 'is_open':
        name = 'open'
    elif name == 'purchased':
        name = 'purchase'
    truth = value == equal
    if name == 'purchase' and truth:
        return (('purchase', True, True), ('open', True, True))
    return ((name, True, truth),)


def _check_pair(left, right):
    if 'SOFT' in (left['kind'], right['kind']):
        return
    if not TimeSpan(left['valid_from'], left['valid_to']).overlaps(
            TimeSpan(right['valid_from'], right['valid_to'])):
        return
    for a, eq_a, v in _literals(left):
        for b, eq_b, w in _literals(right):
            if a != b:
                continue
            different_assignments = eq_a and eq_b and v != w
            denied_assignment = eq_a != eq_b and v == w
            if different_assignments or denied_assignment:
                raise ConstraintViolation(f"{left['target_id']}: {left['predicate']} conflicts "
                                          f"with {right['predicate']} at "
                                          f"{max(left['valid_from'], right['valid_from'])}")


def _load(overlay, cid):
    raw = overlay.get('constraints/' + cid)
    if not isinstance(raw, Mapping) or raw.keys() != _SPEC | _META or raw['constraint_id'] != cid:
        raise ConstraintViolation(f'missing or invalid constraint: {cid}')
    return _normalize(thaw(raw))


def _check_close(record, marker):
    if (not isinstance(marker, Mapping) or marker.keys() != {'target_constraint_id', 'closed_at', 'event_id'}
            or marker['target_constraint_id'] != record['constraint_id']):
        raise ConstraintViolation('invalid termination marker')
    _identifier(marker['event_id'], 'event_id')
    end = _minute(marker['closed_at'], 'closed_at')
    if record['granularity'] not in ('persistent', 'long_term') or end <= record['valid_from']:
        raise ConstraintViolation('closure outside constraint lifetime')


class ConstraintEngine:
    @staticmethod
    def resolve_effective_constraints(overlay: Overlay, target_id) -> list[dict]:
        """Return detached history with ends clipped, not just currently live facts."""
        prefix = '@constraint/' + _identifier(target_id, 'target_id') + '/'
        result = []
        for key, cid in overlay.scan_prefix(prefix):
            _identifier(cid, 'constraint_id')
            record = _load(overlay, cid)
            if record['target_id'] != target_id or key != f"{prefix}{record['valid_from']}/{cid}":
                raise ConstraintViolation('constraint index target mismatch')
            marker = overlay.get('@constraint_closed/' + cid)
            if marker is not None:
                _check_close(record, marker)
                record['valid_to'] = marker['closed_at']
            result.append(record)
        return sorted(result, key=lambda r: (r['valid_from'], r['constraint_id']))

    @classmethod
    def validate_retroactive_admission(cls, overlay: Overlay, candidate_constraints) -> None:
        """Read-only. Check each target once, including earlier peers in this batch."""
        if not isinstance(candidate_constraints, (list, tuple)):
            raise ConstraintViolation('expected a list of constraints')
        histories = {}
        ids = set()
        for candidate in candidate_constraints:
            record = _normalize(candidate)
            cid = record.get('constraint_id')
            if cid is not None:
                if cid in ids or overlay.get('constraints/' + cid) is not None:
                    raise ConstraintViolation(f'duplicate constraint_id: {cid}')
                ids.add(cid)
            target = record['target_id']
            if target not in histories:
                histories[target] = cls.resolve_effective_constraints(overlay, target)
            for other in histories[target]:
                _check_pair(record, other)
            histories[target].append(record)

    @classmethod
    def add(cls, overlay: Overlay, spec, cid, source_event_id, recorded_at, valid_time) -> dict:
        record = _normalize(spec, valid_time=_minute(valid_time, 'valid_time'))
        record.update(constraint_id=_identifier(cid, 'constraint_id'),
                      source_event_id=_identifier(source_event_id, 'source_event_id'),
                      recorded_at=_minute(recorded_at, 'recorded_at'))
        cls.validate_retroactive_admission(overlay, [record])
        index = f"@constraint/{record['target_id']}/{record['valid_from']}/{cid}"
        if overlay.get(index) is not None or overlay.get('@constraint_closed/' + cid) is not None:
            raise ConstraintViolation('orphaned constraint index or marker')
        child = overlay.fork_child()
        child.put('constraints/' + cid, record)
        child.put(index, cid)
        child.merge_into_parent()
        return record

    @staticmethod
    def close(overlay: Overlay, target_constraint_id, closed_at, event_id) -> dict:
        cid = _identifier(target_constraint_id, 'target_constraint_id')
        record = _load(overlay, cid)
        key = '@constraint_closed/' + cid
        marker = {'target_constraint_id': cid, 'closed_at': closed_at, 'event_id': event_id}
        _check_close(record, marker)
        previous = overlay.get(key)
        if previous is not None:
            _check_close(record, previous)
            if previous != marker:
                raise ConstraintViolation(f'conflicting closure: {cid}')
        else:
            overlay.put(key, marker)
        return marker
