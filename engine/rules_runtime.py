"""Story Rules v2 interpreter for characters, graph properties and components."""
from collections import defaultdict
import hashlib
import json
import operator

from rule_ir import CHARACTER, LIMIT, MAX_GRAPH_CHANGES, MAX_GRAPH_WORK, validate_rule
from stdlib import known_actor_fields
from type_system.expressions import unwrap_optional
from type_system.values import resolve_value, validate_value, capabilities, adjust_value


_OPS = {'add': operator.add, 'sub': operator.sub, 'mul': operator.mul, 'min': min, 'max': max,
        'eq': operator.eq, 'ne': operator.ne, 'lt': operator.lt, 'gt': operator.gt,
        'le': operator.le, 'ge': operator.ge, 'not': operator.not_, 'and': operator.and_, 'or': operator.or_}


def manifest(packs):
    return [{'id': p['id'], 'version': p['version'], 'sha256': hashlib.sha256(
        json.dumps(p, sort_keys=True, separators=(',', ':')).encode()).hexdigest()} for p in packs]


def _checked(value):
    if type(value) is int and abs(value) > LIMIT:
        raise ValueError('规则整数溢出')
    return value


def _eval(expr, bindings):
    if not isinstance(expr, dict):
        return expr
    if 'get' in expr:
        return _checked(bindings[expr['get']])
    args = [_eval(arg, bindings) for arg in expr['args']]
    if None in args:
        return None
    return _checked(_OPS[expr['op']](*args))


def _deltas(effects, bindings, prefix):
    changes = defaultdict(int)
    for effect in effects:
        field = effect['field']
        if bindings[prefix + field] is None or _eval(effect['when'], bindings) is not True:
            continue
        delta = _eval(effect['value'], bindings)
        if delta is not None:
            changes[field] += delta
    return sorted(changes.items())


def _native_spec(definitions, field, write):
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


def _property_plans(state):
    # Bind even conditional reads to declared numeric fields, never to structural attributes.
    graph, definitions = state['graph'], state['definitions']
    plans = {'character': {}, 'node': {}, 'edge': {}, 'component': {}}
    for pack in state['rulesets']:
        for rule in pack['rules']:
            select = rule['select']
            fields, cost = validate_rule(rule)
            if select == CHARACTER:
                kind, name = 'character', CHARACTER
            else:
                kind, name = select['kind'], select['type']
                declarations = definitions['components'] if kind == 'component' else graph[kind + '_types']
                declaration = declarations.get(name)
                if declaration is None:  # A story may introduce this type in a later turn.
                    continue
            plan = plans[kind].setdefault(name, {'types': {}, 'effects': [], 'cost': 0})
            targets = {effect['field'] for effect in rule['effects']}
            for field in sorted(fields):
                if kind == 'character':
                    spec = _native_spec(definitions, field, field in targets)
                    if spec is None:
                        plan['types'][field] = None
                        continue
                else:
                    if kind == 'component':
                        property_id = declaration['properties'].get(field)
                        meta = definitions['properties'].get(property_id)
                    else:
                        meta = declaration['fields'].get(field)
                    if not meta:
                        raise ValueError(f'未声明的规则属性 {name}.{field}')
                    spec = resolve_value(definitions, meta['type'])
                caps = capabilities(spec)
                if 'numeric' not in caps or (field in targets and 'additive' not in caps):
                    raise ValueError(f'{name}.{field} 缺少规则所需的数值或增减能力')
                plan['types'][field] = spec
            plan['effects'].extend(rule['effects'])
            plan['cost'] += cost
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


def _conflicts(patch, field):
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
        _checked(value['capacity'])
        return value['capacity' if native and field.endswith('.capacity') else 'current'], target, key
    validate_value(spec, value)
    return value, target, key


def _property_changes(state, minutes, edits):
    plans = _property_plans(state)
    budget, remaining = MAX_GRAPH_WORK, MAX_GRAPH_CHANGES
    for kind, by_type in plans.items():
        if not by_type:
            continue
        native = kind == 'character'
        scope = 'person.' if native else 'properties.'
        for actor, prefix, props, plan in _instances(state, kind, by_type):
            budget -= plan['cost']
            if budget < 0:
                raise ValueError('规则计算量超限')
            bindings = {'event.minutes': minutes}
            if native:
                # Only physical location supplies a room, not network observation sources.
                room = {}
                if 'spatial' in props:
                    room = state['scenes'][props['spatial']['scene']]['environment'] or {}
                bindings.update({'person.posture': props.get('posture'), 'room.temperature': room.get('temperature'),
                                 'room.humidity': room.get('humidity')})
            slots = {}
            for field, spec in plan['types'].items():
                try:
                    old, target, key = _read(props, field, spec, native)
                except ValueError as exc:
                    raise ValueError(f'{actor}.{prefix}{field}: {exc}') from exc
                bindings[scope + field] = _checked(old)
                slots[field] = target, key
            for field, delta in _deltas(plan['effects'], bindings, scope):
                target, key = slots[field]
                spec = plan['types'][field]
                value = adjust_value(spec, target[key], _checked(delta), clamp=True)
                if value == target[key]:
                    continue
                remaining -= 1
                if remaining < 0:
                    raise ValueError('规则变更数量超限')
                if native and _conflicts(edits.get(actor, {}), field):
                    raise ValueError(f'规则已结算 {actor}.{field}，请勿重复修改')
                if spec['type'] == 'Resource':
                    target, key, value = target[key], 'current', value['current']
                yield actor, prefix + field, target, key, _checked(value)


def settle(state, minutes, edits):
    """Stage all changes against pre-turn facts before writing to the working copy."""
    if not state['rulesets'] or not minutes:
        return []
    changes = list(_property_changes(state, minutes, edits))
    effects = []
    for actor, field, target, key, value in changes:
        effects.append({'actor': actor, 'field': field, 'before': target[key], 'after': value})
        target[key] = value
    return effects
