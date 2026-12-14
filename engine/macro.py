"""Branch-local macro fields. Intervals are half-open; scopes run outermost first."""

from collections.abc import Mapping
from fractions import Fraction
from math import isfinite
import re

from overlay import Overlay


_NUMERIC = ('Integer', 'Decimal')
_INTERVAL = {'field_id', 'scope_node_id', 'key', 'value', 'valid_from', 'valid_to'}
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]*')


def _identifier(value):
    if type(value) is not str or not _ID.fullmatch(value):
        raise ValueError('Invalid macro identifier')
    return value


def _tags(values):
    if not isinstance(values, (list, tuple, set, frozenset)):
        raise ValueError('Expected a collection of tags')
    tags = set(map(_identifier, values))
    if len(tags) != len(values):
        raise ValueError('Duplicate macro tag')
    return tags


def _time(value):
    if type(value) is not int or value < 0:
        raise ValueError('Macro time must be a nonnegative integer')
    return value


def _number(value, kind='Decimal'):
    # The JSON decimal spelling is exact, independent of float addition order
    # and the caller's decimal context. Round only at the public boundary.
    if type(value) is int:
        return Fraction(value)
    if kind == 'Decimal' and type(value) is float and isfinite(value):
        return Fraction(str(value))
    raise ValueError(f'Expected a finite {kind}')


def _validate_value(spec, value):
    kind = spec['type']
    if kind in _NUMERIC:
        number = _number(value, kind)
        # Contributions are deltas, not standalone values of the bounded field.
        if spec['merge'] == 'override':
            if ('min' in spec and number < _number(spec['min']) or
                    'max' in spec and number > _number(spec['max'])):
                raise ValueError('Override outside declared bounds')
    elif kind == 'Boolean':
        if type(value) is not bool:
            raise ValueError('Expected a Boolean')
    elif type(value) is not str or not value.strip() or (kind == 'Enum' and value not in spec['values']):
        raise ValueError(f'Invalid {kind} value')


def _finish(spec, value, factor):
    if spec['type'] not in _NUMERIC:
        return value
    value *= factor
    if 'min' in spec:
        value = max(value, _number(spec['min']))
    if 'max' in spec:
        value = min(value, _number(spec['max']))
    if spec['type'] == 'Integer':
        return round(value)  # nearest, ties to even
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError('Macro result exceeds finite decimal range') from exc


class MacroFieldEngine:
    """All state belongs to the supplied overlay, including uniqueness checks."""

    def declare(self, overlay: Overlay, key, spec):
        path = 'macro/spec/' + _identifier(key)
        if overlay.get(path) is not None:
            raise ValueError(f'Macro already declared: {key}')
        if not isinstance(spec, Mapping) or not {'type', 'merge'} <= spec.keys():
            raise ValueError('Macro declaration requires type and merge')
        kind, merge = spec['type'], spec['merge']
        if kind not in (*_NUMERIC, 'Boolean', 'Text', 'Enum'):
            raise ValueError('Unknown macro type')
        if merge != 'override' and not (merge == 'accumulate' and kind in _NUMERIC):
            raise ValueError('Invalid macro merge policy for type')
        allowed = {'type', 'merge', 'affected_tags'}
        if kind in _NUMERIC:
            allowed.update(('min', 'max'))
            bounds = {k: _number(spec[k], kind) for k in ('min', 'max') if k in spec}
            if len(bounds) == 2 and bounds['min'] > bounds['max']:
                raise ValueError('Macro min exceeds max')
        elif kind == 'Enum':
            allowed.add('values')
            values = spec.get('values')
            if (not isinstance(values, (list, tuple)) or not values or
                    any(type(v) is not str or not v.strip() for v in values) or len(set(values)) != len(values)):
                raise ValueError('Enum requires distinct nonempty strings')
        if spec.keys() - allowed:
            raise ValueError('Unexpected macro declaration field')
        tags = sorted(_tags(spec.get('affected_tags', ())))
        overlay.put(path, {**spec, 'affected_tags': tags})

    def add(self, overlay: Overlay, interval):
        if not isinstance(interval, Mapping) or interval.keys() != _INTERVAL:
            raise ValueError('Invalid macro interval fields')
        field_id = _identifier(interval['field_id'])
        scope = _identifier(interval['scope_node_id'])
        key = _identifier(interval['key'])
        path = 'macro/field/' + field_id
        if overlay.get(path) is not None:
            raise ValueError(f'Duplicate macro field_id: {field_id}')
        spec = overlay.get('macro/spec/' + key)
        if spec is None:
            raise ValueError(f'Undeclared macro: {key}')
        start, end = _time(interval['valid_from']), interval['valid_to']
        if end is not None and _time(end) <= start:
            raise ValueError('Macro interval must have positive duration')
        _validate_value(spec, interval['value'])

        prefix = f'@macro/{scope}/{key}/'
        if spec['merge'] == 'override':
            for _, (left, right) in overlay.scan_prefix(prefix):
                if (end is None or left < end) and (right is None or start < right):
                    raise ValueError(f'Overlapping macro overrides: {scope}/{key}')
        child = overlay.fork_child()
        child.put(path, interval)
        child.put(prefix + field_id, [start, end])
        child.merge_into_parent()

    def evaluate_entity_context(self, overlay: Overlay, scope_chain, entity_tags, at_time, sensitivity=None) -> dict:
        """Match any affected tag. Scale numeric results by field key, then clamp once."""
        _time(at_time)
        if not isinstance(scope_chain, (tuple, list)) or not scope_chain:
            raise ValueError('Expected an ordered, nonempty scope chain')
        if len(set(map(_identifier, scope_chain))) != len(scope_chain):
            raise ValueError('Repeated scope in macro chain')
        tags = _tags(entity_tags)
        specs, factors, merged = {}, {}, {}
        if sensitivity is not None:
            if not isinstance(sensitivity, Mapping):
                raise ValueError('Expected sensitivity by macro key')
            for key, factor in sensitivity.items():
                spec = overlay.get('macro/spec/' + _identifier(key))
                multiplier = _number(factor)
                if spec is None or spec['type'] not in _NUMERIC or multiplier < 0:
                    raise ValueError(f'Invalid sensitivity for {key}')
                specs[key] = spec
                factors[key] = multiplier

        for scope in scope_chain:
            prefix = f'@macro/{scope}/'
            overrides = set()
            for path, (start, end) in overlay.scan_prefix(prefix):
                if start > at_time or (end is not None and at_time >= end):
                    continue
                key, field_id = path[len(prefix):].split('/')
                if key not in specs:
                    specs[key] = overlay.get('macro/spec/' + key)
                spec = specs[key]
                if spec['affected_tags'] and tags.isdisjoint(spec['affected_tags']):
                    continue
                value = overlay.get('macro/field/' + field_id)['value']
                if spec['type'] in _NUMERIC:
                    value = _number(value)
                if spec['merge'] == 'accumulate':
                    value += merged.get(key, 0)
                else:
                    # Sibling overlays may have admitted overlapping writes independently.
                    if key in overrides:
                        raise ValueError(f'Overlapping macro overrides: {scope}/{key}')
                    overrides.add(key)
                merged[key] = value

        return {key: _finish(specs[key], merged[key], factors.get(key, 1)) for key in sorted(merged)}
