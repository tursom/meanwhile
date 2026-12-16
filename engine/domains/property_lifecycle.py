"""Property deadlines belong to the owning record, not to the global GC roots."""

from dataclasses import dataclass
from functools import lru_cache

from domains.lifecycle import Clock, _run
from property_types import GROUPS
from type_system.expressions import unwrap_optional


@lru_cache(maxsize=256)
def _paths(rules, name):
    """Compile the immutable native field bindings, including nested extension maps."""
    spec = rules.types[name]
    paths = []
    for alias, ref in spec.properties.items():
        life = rules.catalogue.properties[ref].lifecycle
        if life:
            paths.append(((alias,), life.model_dump()))
    for alias, field in spec.fields.items():
        kind = unwrap_optional(field)
        if kind == 'core.Extensions':
            paths.append(((alias,), None))
        elif kind in rules.types and rules.types[kind].type == 'Struct':
            paths.extend(((alias, *path), life) for path, life in _paths(rules, kind))
    return paths


@dataclass
class Slot:
    record: str
    path: str
    target: dict
    key: str
    life: dict | None
    written: bool
    extension: bool = False

    def binding(self):
        return dict(record=self.record, path=self.path, entry=self.target[self.key],
                    life=self.life, written=self.written, extension=self.extension)

    def apply(self, action, value):
        if action == 'remove':
            del self.target[self.key]
        elif action == 'set':
            self.target[self.key] = value
        else:
            self.target[self.key][action] = value


def _native(definitions, record, obj, paths, edits, effects):
    for path, life in paths:
        target, patch = obj, edits
        for part in path[:-1]:
            target = target.get(part)
            if target is None:
                break
            patch = patch.get(part) or {}
        key = path[-1]
        if target is None or key not in target:
            continue
        if life:
            name = '.'.join(path)
            yield Slot(record, name, target, key, life, key in patch or name in effects)
            continue
        entries = target[key]
        for alias, entry in list(entries.items()):
            prop = definitions['properties'].get(entry.get('property'), {})
            policy = prop.get('lifecycle')
            edit = patch.get(key, {}).get(alias) or {}
            written = bool(edit.keys() & {'value', 'increase', 'decrease'})
            yield Slot(record, '.'.join((*path, alias)), entries, alias, policy, written, True)


def _slots(state, turn, effects):
    from contracts import for_registry
    definitions = state['definitions']
    rules = for_registry(definitions)
    changes = turn.get('changes', {})
    for kind, name in GROUPS.items():
        if name not in rules.types:
            continue
        paths = _paths(rules, name)
        if not paths:
            continue
        if kind == 'world':
            yield from _native(definitions, kind, state[kind], paths, changes.get(kind, {}), ())
            continue
        group = kind + 's'
        for key, obj in state[group].items():
            edits = changes.get(group, {}).get(key, {})
            yield from _native(definitions, f'{group}/{key}', obj, paths, edits, effects.get(key, ()))
    for owner, attached in state['components'].items():
        for name, values in attached.items():
            edits = turn.get('components', {}).get(owner, {}).get(name) or {}
            for alias, ref in definitions['components'][name]['properties'].items():
                life = definitions['properties'][ref].get('lifecycle')
                if life:
                    path = f'{name}.{alias}'
                    yield Slot('components/' + owner, path, values, alias, life,
                               alias in edits or path in effects.get(owner, ()))
    graph = state['graph']
    edits = turn.get('graph', {})
    for kind in ('node', 'edge'):
        group = kind + 's'
        for key, obj in graph[group].items():
            owner = f'{kind}:{key}'
            fields = graph[kind + '_types'].get(obj['type'], {}).get('fields', {})
            for alias, value in fields.items():
                life = value.get('lifecycle')
                if life and alias in obj['properties']:
                    written = (key in edits.get(group, {}) or alias in edits.get('property_edits', {}).get(owner, {})
                               or alias in effects.get(owner, ()))
                    yield Slot(f'graph/{group}/{key}', alias, obj['properties'], alias, life, written)


def _apply(state, now, op, *, writes=None, loading=False):
    turn = state['turn'] if writes is not None else {}
    slots = list(_slots(state, turn, writes or {}))
    result = _run(op, turn=now.turn, minute=now.minute, loading=loading,
                  expiry=state['tracking']['expiry'], slots=[slot.binding() for slot in slots])
    for index, action, value in result['edits']:
        slots[index].apply(action, value)
    state['tracking']['expiry'] = result['expiry']


def sync(state, writes=None):
    """Reconcile validated bindings. Only fresh operations, never recorded history, renew."""
    _apply(state, Clock.read(state), 'property_sync', writes=writes)


def expire(state, now, *, loading=False):
    """Use the same deadline and action for a loaded slice and a dormant block."""
    if state['tracking']['expiry'] or loading:
        _apply(state, now, 'expire', loading=loading)


def encode(state, path, obj):
    deadlines = state['tracking']['expiry'].get(path)
    if deadlines:
        obj['$expiry'] = deadlines
        # Store just the absolute deadline, never a second relative countdown.
        if not path.startswith('graph/'):
            for field in deadlines:
                entry = obj
                for key in field.split('.'):
                    entry = entry[key]
                if isinstance(entry, dict):
                    entry.pop('remaining_minutes', None)
    return obj


def decode_record(state, path, obj):
    if '$expiry' in obj:
        deadlines = obj.pop('$expiry')
        if not isinstance(deadlines, dict) or not deadlines:
            raise ValueError('属性期限数据无效')
        state['tracking']['expiry'][path] = deadlines
    return obj


def decode(state):
    """Apply only deadlines of records in this view. Never mutate the hot frame."""
    try:
        expire(state, Clock.read(state), loading=True)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError('属性期限数据无效') from exc
