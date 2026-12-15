"""Property deadlines belong to the owning record, not to the global GC roots."""

from dataclasses import dataclass
from functools import lru_cache

from domains.lifecycle import Clock
from property_types import GROUPS
import runtime.lifecycle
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

    @property
    def unit(self):
        return 'turn' if self.life and self.life['turns'] else 'minute'

    def active(self):
        value = self.target[self.key]
        if self.extension:
            value = value['value']
        condition = self.life['when']
        action = self.life['on_expire']
        return (value is not None and (not condition or value == condition['equals'])
                and not (isinstance(action, dict) and value == action['reset']))

    def expire(self):
        action = self.life['on_expire'] if self.life else 'remove'
        if action == 'remove':
            del self.target[self.key]
        elif action == 'clear':
            self.target[self.key] = None
        elif self.extension:
            self.target[self.key]['value'] = action['reset']
        else:
            self.target[self.key] = action['reset']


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
            if policy and (entry.get('remaining_minutes') is not None or entry.get('lifecycle') or
                           policy['on_expire'] == 'clear'):
                raise ValueError('扩展不能覆盖属性期限或使用 clear')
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


def sync(state, writes=None):
    """Reconcile validated bindings. Only fresh operations, never recorded history, renew."""
    now = Clock.read(state)
    previous = state['tracking']['expiry']
    deadlines = {}
    turn = state['turn'] if writes is not None else {}
    for slot in _slots(state, turn, writes or {}):
        life = slot.life
        if not life:
            # An instance countdown is a one-shot remove policy, not a renewable property.
            remaining = slot.target[slot.key]['remaining_minutes']
            if remaining is None:
                continue
            end = runtime.lifecycle.deadline(now.minute, remaining)
        else:
            if not slot.active():
                continue
            end = previous.get(slot.record, {}).get(slot.path)
            unit = slot.unit
            current = getattr(now, unit)
            limit = runtime.lifecycle.deadline(current, life[unit + 's'])
            if end is None or (slot.written and life['refresh'] == 'write'):
                end = limit
            if runtime.lifecycle.first_due((unit, current, end)) is not None or end > limit:
                raise ValueError('属性期限无效')
        deadlines.setdefault(slot.record, {})[slot.path] = end
    state['tracking']['expiry'] = deadlines


def expire(state, now, *, loading=False):
    """Use the same deadline and action for a loaded slice and a dormant block."""
    deadlines = state['tracking']['expiry']
    if not deadlines and not loading:
        return
    for slot in _slots(state, {}, {}):
        record = deadlines.get(slot.record, {})
        end = record.get(slot.path)
        if end is None:
            if loading and slot.life and slot.active():
                raise ValueError('缺失属性期限')
            continue
        unit = slot.unit
        if type(end) is not int or end <= 0 or (slot.life and not slot.active()):
            raise ValueError('属性期限无效')
        if runtime.lifecycle.first_due((unit, getattr(now, unit), end)) is not None:
            slot.expire()
            del record[slot.path]
            if not record:
                del deadlines[slot.record]
        elif not slot.life:
            slot.target[slot.key]['remaining_minutes'] = end - now.minute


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
