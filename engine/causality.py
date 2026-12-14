"""Immutable causal events and transactional projections onto an Overlay."""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
import json

from beliefs import BeliefEngine, check_id
from constraints import ConstraintEngine
from overlay import canonical_freeze, thaw


def _time(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f'Invalid {name}')


def _check_json(value):
    if isinstance(value, Mapping):
        for key, item in value.items():
            if type(key) is not str or not key.strip() or not key.isprintable():
                raise ValueError('Invalid object key')
            _check_json(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _check_json(item)
    elif value is not None and type(value) not in (int, str, bool, float):
        raise ValueError('Invalid event value')


class ImmutableFactConflict(ValueError):
    pass


@dataclass(frozen=True)
class CausalEvent:
    event_id: str
    valid_time: int
    event_type: str
    facts: Mapping = field(default_factory=dict)
    causal_parents: tuple = ()
    actor_ids: tuple = ()
    target_ids: tuple = ()
    location_id: str | None = None
    projections_spec: tuple = ()
    recorded_at: int = 0

    def __post_init__(self):
        check_id(self.event_id, 'event_id')
        check_id(self.event_type, 'event_type')
        if self.location_id is not None:
            check_id(self.location_id, 'location_id')
        _time(self.valid_time, 'valid_time')
        if not isinstance(self.facts, Mapping):
            raise ValueError('facts must be an object')
        for name in ('causal_parents', 'actor_ids', 'target_ids'):
            values = getattr(self, name)
            if not isinstance(values, (list, tuple)):
                raise ValueError(f'Invalid {name}')
            for value in values:
                check_id(value, name)
            if len(values) != len(set(values)):
                raise ValueError(f'Duplicate {name}')
            object.__setattr__(self, name, tuple(values))
        if self.event_id in self.causal_parents:
            raise ValueError('Self-parent event')
        if not isinstance(self.projections_spec, (list, tuple)) or not all(
                isinstance(spec, Mapping) for spec in self.projections_spec):
            raise ValueError('Invalid projections_spec')
        for name in ('facts', 'projections_spec'):
            value = getattr(self, name)
            _check_json(value)
            object.__setattr__(self, name, canonical_freeze(value))


def _event(raw, node_id):
    _time(node_id, 'node_id')
    if isinstance(raw, CausalEvent):
        return replace(raw, recorded_at=node_id)
    if not isinstance(raw, Mapping) or raw.keys() - {f.name for f in fields(CausalEvent)}:
        raise ValueError('Invalid event or unknown event field')
    if not {'event_id', 'valid_time', 'event_type'} <= raw.keys():
        raise ValueError('Missing event_id, valid_time or event_type')
    return CausalEvent(**{**raw, 'recorded_at': node_id})


def _body(record):
    # JSON comparison distinguishes bool, int and float, unlike Python equality.
    data = thaw(record)
    del data['recorded_at']
    return json.dumps(data, sort_keys=True, allow_nan=False)


def _project_specs(overlay, event):
    constraints = ConstraintEngine()
    # Close first, but retain the original spec index for stable projection IDs.
    for spec in event.projections_spec:
        if spec.get('type') == 'close_persistent':
            if spec.keys() - {'type', 'target_constraint_id', 'closed_at'}:
                raise ValueError('Unknown closure field')
            target = check_id(spec.get('target_constraint_id'), 'target_constraint_id')
            if spec.get('closed_at', event.valid_time) != event.valid_time:
                raise ValueError('Termination must coincide with its event')
            constraints.close(overlay, target, event.valid_time, event.event_id)

    for index, spec in enumerate(event.projections_spec):
        kind = spec.get('type')
        if kind == 'constraint':
            constraints.add(overlay, thaw(spec), f'{event.event_id}:c:{index}', event.event_id,
                            event.recorded_at, event.valid_time)
        elif kind == 'belief':
            BeliefEngine().add(overlay, spec, event, index)
        elif kind == 'director_candidate':
            from director import register_candidate

            register_candidate(overlay, thaw(spec), event.valid_time)
        elif kind != 'close_persistent':
            raise ValueError('Unknown projection type')
    if event.event_type == 'menu_update':
        menu = event.facts.get('menu')
        if (not event.location_id or not event.location_id.startswith('scene:') or
                not isinstance(menu, Mapping) or not menu):
            raise ValueError('menu_update 需要场景和有效菜单')
        for i, (name, price) in enumerate(menu.items()):
            if type(price) is not int or price < 0:
                raise ValueError('商品价格必须为非负整数')
            spec = dict(type='constraint', target_id=event.location_id, kind='HARD',
                        granularity='point', predicate='menu', op='contains', value=name)
            constraints.add(overlay, spec, f'{event.event_id}:menu:{i}', event.event_id,
                            event.recorded_at, event.valid_time)


class EventProjector:
    def project(self, overlay, event, node_id):
        event = _event(event, node_id)
        if event.event_id.startswith('outcome:'):
            raise ValueError('outcome: 事件只能由变换结果生成')
        return self._project(overlay, event)

    def project_outcome(self, overlay, node_id, key, outcome, actors, targets, specs):
        """The receipt stays on the timeline; never replay or copy its effects here."""
        _time(node_id, 'node_id')
        if any(spec['type'] not in ('belief', 'constraint') for spec in specs):
            raise ValueError('结果只允许投影信念和约束')
        event = CausalEvent(event_id='outcome:' + key, event_type=outcome['type'],
                            valid_time=outcome['at'], recorded_at=node_id,
                            facts={'outcome_id': outcome['id']}, actor_ids=actors,
                            target_ids=targets, projections_spec=specs)
        return self._project(overlay, event)

    def _project(self, overlay, event):
        key = f'causal/events/{event.event_id}'
        record = canonical_freeze(event)
        previous = overlay.get(key)
        if previous is not None:
            if _body(previous) != _body(record):
                raise ImmutableFactConflict(f'Conflicting event_id: {event.event_id}')
            return False

        for parent_id in event.causal_parents:
            parent = overlay.get(f'causal/events/{parent_id}')
            if parent is None:
                raise ValueError(f'Missing parent: {parent_id}')
            if parent['valid_time'] > event.valid_time or parent['recorded_at'] > event.recorded_at:
                raise ValueError(f'Parent in the future: {parent_id}')

        child = overlay.fork_child()
        child.put(key, record)
        _project_specs(child, event)
        child.merge_into_parent()
        return True
