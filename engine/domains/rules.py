"""Bind compiled selections to registered values and publish a complete turn atomically."""
from dataclasses import dataclass

from compiler import expressions
from compiler.adjustments import Adjustment
from runtime import adjustments
from stdlib import known_actor_fields
from type_system.expressions import unwrap_optional
from type_system.values import resolve_value, validate_value, capabilities, adjust_value

from .rulebook import CHARACTER, LIMIT, MAX_GRAPH_CHANGES, MAX_GRAPH_WORK, LOWER, Selection, compile_bundle


def checked(value):
    if type(value) is int and abs(value) > LIMIT:
        raise ValueError('规则整数溢出')
    return value


def compare(op, left, right):
    """Numeric core.System predicates use the same scalar comparisons."""
    if op not in ('lt', 'le', 'gt', 'ge', 'eq', 'ne'):
        raise ValueError('未知数值比较')
    test = {'op': LOWER.get(op, op), 'args': [left, right]}
    return expressions.evaluate({'op': 'not', 'args': [test]} if op == 'ne' else test, {})


def native_spec(definitions, field, write):
    """Follow only struct declarations, never profile data, maps, joins or extensions."""
    structs = definitions['structs']
    struct = structs[CHARACTER]
    path = field.removesuffix('.capacity').split('.')
    if path[0] not in struct['fields'] and path[0] in known_actor_fields():
        return None  # Disabled standard library module. No instance can supply this value.
    for index, key in enumerate(path):
        declaration = struct['fields'].get(key)
        if not declaration or key in struct.get('joins', {}):
            raise ValueError(f'未声明的原生属性 {field}')
        if write and (key in struct.get('readonly', ()) or not struct.get('operations', ['set'])):
            raise ValueError(f'只读的原生属性 {field}')
        name = unwrap_optional(declaration)
        if index < len(path) - 1:
            if name not in structs:
                raise ValueError(f'无效的原生属性路径 {field}')
            struct = structs[name]
    ref = struct.get('properties', {}).get(key)
    meta = definitions['properties'].get(ref)
    if not meta or meta['type'] != name:
        raise ValueError(f'未绑定的原生属性 {field}')
    spec = definitions['types'][name]
    if field.endswith('.capacity') and spec['type'] != 'Resource':
        raise ValueError(f'非资源属性不能读取容量 {field}')
    return spec


@dataclass(frozen=True)
class Bound:
    selection: Selection
    specs: dict[str, dict | None]
    program: tuple[Adjustment, ...]


def _bind(state, selections):
    """Resolve every read and write, even for guards that will never fire."""
    graph, definitions = state['graph'], state['definitions']
    plans = {'character': {}, 'node': {}, 'edge': {}, 'component': {}}
    for selection in selections:
        kind, name = selection.kind, selection.name
        if kind != 'character':
            declarations = definitions['components'] if kind == 'component' else graph[kind + '_types']
            declaration = declarations.get(name)
            if declaration is None:  # New types can first match on a later turn.
                continue
        specs = {}
        for field in sorted(selection.properties):
            write = field in selection.writes
            if kind == 'character':
                spec = native_spec(definitions, field, write)
            else:
                if kind == 'component':
                    ref = declaration['properties'].get(field)
                    meta = definitions['properties'].get(ref)
                else:
                    meta = declaration['fields'].get(field)
                if not meta:
                    raise ValueError(f'未声明的规则属性 {name}.{field}')
                spec = resolve_value(definitions, meta['type'])
            if spec is not None:
                caps = capabilities(spec)
                if 'numeric' not in caps or (write and 'additive' not in caps):
                    raise ValueError(f'{name}.{field} 缺少规则所需的数值或增减能力')
            specs[field] = spec
        plans[kind][name] = Bound(selection, specs, tuple(selection.effects))
    return plans


def _instances(state, kind, by_type):
    if kind == 'character':
        for who, person in sorted(state['characters'].items()):
            yield who, '', person, by_type[CHARACTER]
    elif kind == 'component':
        for owner, components in sorted(state['components'].items()):
            for name in sorted(components.keys() & by_type.keys()):
                yield owner, name + '.', components[name], by_type[name]
    else:
        for key, obj in sorted(state['graph'][kind + 's'].items()):
            if obj['type'] in by_type:
                yield f'{kind}:{key}', '', obj['properties'], by_type[obj['type']]


def conflicts(patch, field):
    for key in field.split('.'):
        if not isinstance(patch, dict):
            return True  # An ancestor was cleared or replaced.
        if key not in patch:
            return False
        patch = patch[key]
    return True


def _read(props, field, spec, native):
    """Return the expression scalar and its storage slot; missing native values stay unknown."""
    if spec is None:
        return None, None, None
    target, key = props, field
    if native:
        *parents, key = field.removesuffix('.capacity').split('.')
        for parent in parents:
            target = target.get(parent)
            if target is None:
                return None, None, None
    value = target.get(key)
    if native and value is None:
        return None, None, None
    if spec['type'] == 'Resource':
        if native and isinstance(value, dict) and value.get('current') is None and 'current' in value:
            # Native resources can have known capacity but unknown current amount.
            validate_value(spec, {**value, 'current': spec.get('min', 0)})
        else:
            validate_value(spec, value)
        checked(value['capacity'])
        return value['capacity' if native and field.endswith('.capacity') else 'current'], target, key
    validate_value(spec, value)
    return value, target, key


def _inputs(selection, state, props, minutes):
    room = {}
    if selection.kind == 'character' and 'spatial' in props:
        room = state['scenes'][props['spatial']['scene']]['environment'] or {}
    frame = {}
    for name, slot in selection.inputs.items():
        if name == 'event.minutes':
            frame[slot] = minutes
        elif name == 'person.posture':
            posture = props.get('posture')
            frame[slot] = None if posture is None else selection.symbols.get(posture, 0)
        else:
            frame[slot] = room.get(name.removeprefix('room.'))
    return frame


def _property_changes(state, plans, minutes, edits, recorder):
    budget, remaining = MAX_GRAPH_WORK, MAX_GRAPH_CHANGES
    for kind, by_type in plans.items():
        if not by_type:
            continue
        native = kind == 'character'
        for actor, prefix, props, plan in _instances(state, kind, by_type):
            selection = plan.selection
            budget -= selection.cost
            if budget < 0:
                raise ValueError('规则计算量超限')
            frame = _inputs(selection, state, props, minutes)
            slots = {}
            for field, spec in plan.specs.items():
                try:
                    old, target, key = _read(props, field, spec, native)
                except ValueError as exc:
                    raise ValueError(f'{actor}.{prefix}{field}: {exc}') from exc
                frame[selection.properties[field]] = checked(old)
                slots[field] = target, key
            deltas = adjustments.contributions(plan.program, frame, check=checked)
            if recorder is not None:
                recorder.record('rules', (kind, actor, prefix), sorted(deltas.items()), dependencies={
                    'properties': [(name, frame[slot]) for name, slot in selection.properties.items() if slot in frame],
                    'inputs': [(name, frame[slot]) for name, slot in selection.inputs.items()],
                    'writes': sorted(selection.writes),
                })
            for field in sorted(selection.writes):
                delta = deltas.get(selection.properties[field])
                if delta is None:
                    continue
                target, key = slots[field]
                spec = plan.specs[field]
                value = adjust_value(spec, target[key], delta, clamp=True)
                if value == target[key]:
                    continue
                remaining -= 1
                if remaining < 0:
                    raise ValueError('规则变更数量超限')
                if native and conflicts(edits.get(actor, {}), field):
                    raise ValueError(f'规则已结算 {actor}.{field}，请勿重复修改')
                if spec['type'] == 'Resource':
                    target, key, value = target[key], 'current', value['current']
                yield actor, prefix + field, target, key, checked(value)


def settle(state, minutes, edits, *, recorder=None):
    """Stage all changes against pre-turn facts before writing to the working copy."""
    if not state['rulesets'] or not minutes:
        return []
    plans = _bind(state, compile_bundle(state['rulesets']))
    changes = list(_property_changes(state, plans, minutes, edits, recorder))
    effects = []
    for actor, field, target, key, value in changes:
        effects.append({'actor': actor, 'field': field, 'before': target[key], 'after': value})
        target[key] = value
    return effects
