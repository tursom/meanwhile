"""Story Rules v1 interpreter for characters, graph properties and components."""
from collections import defaultdict
import hashlib
import json
import operator

from rule_ir import LIMIT, MAX_GRAPH_CHANGES, MAX_GRAPH_WORK, TARGETS, validate_rule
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


def _character_effects(packs):
    return [effect for pack in packs for rule in pack['rules'] if rule['select'] == 'Character'
            for effect in rule['effects']]


def evaluate(packs, bindings):
    """One character, validated packs, immutable facts. The portable test vectors use this boundary."""
    return _character_values(_character_effects(packs), bindings, {}) if bindings['event.minutes'] else {}


def _character_values(effects, bindings, definitions):
    result = {}
    for field, delta in _deltas(effects, bindings, 'person.'):
        old = _checked(bindings['person.' + field])
        if field == 'body.stamina.current':
            spec = {**resolve_value(definitions, 'Integer'), 'min': 0,
                    'max': _checked(bindings['person.body.stamina.capacity'])}
        else:
            spec = resolve_value(definitions, 'Percentage')
        new = adjust_value(spec, old, _checked(delta), clamp=True)
        if new != old:
            result[field] = new
    return result


def _slot(body, field):
    return (body['stamina'], 'current') if field == 'body.stamina.current' else (body, field.split('.')[1])


def _character_changes(state, minutes, edits):
    effects = _character_effects(state['rulesets'])
    if not effects:
        return
    for who, person in sorted(state['characters'].items()):
        body = person.get('body')
        if body is None:
            continue
        # The native LocatedIn edge is derived from spatial.scene; no global graph scan needed.
        room = state['scenes'][person['spatial']['scene']]['environment'] or {}
        bindings = {'event.minutes': minutes, 'person.posture': person['posture'],
                    'person.body.stamina.capacity': body['stamina']['capacity'],
                    'room.temperature': room.get('temperature'), 'room.humidity': room.get('humidity')}
        for field in TARGETS:
            source, key = _slot(body, field)
            bindings['person.' + field] = source[key]
        manual = edits.get(who, {}).get('body', {})
        for field, value in _character_values(effects, bindings, state.get('definitions', {})).items():
            target, key = _slot(body, field)
            patch = manual.get('stamina', {}) if manual and field == 'body.stamina.current' else manual
            if patch is None or key in patch:
                raise ValueError(f'规则已结算 {who}.{field}，请勿重复修改')
            yield who, field, target, key, value


def _property_plans(state):
    # Bind even conditional reads to declared numeric fields, never to structural attributes.
    graph, definitions = state.get('graph', {}), state.get('definitions', {})
    plans = {'node': {}, 'edge': {}, 'component': {}}
    for pack in state['rulesets']:
        for rule in pack['rules']:
            select = rule['select']
            if select == 'Character':
                continue
            fields, cost = validate_rule(rule)
            kind, name = select['kind'], select['type']
            declarations = (definitions.get('components', {}) if kind == 'component'
                            else graph.get(kind + '_types', {}))
            declaration = declarations.get(name)
            if declaration is None:  # A story may introduce this type in a later turn.
                continue
            plan = plans[kind].setdefault(name, {'types': {}, 'effects': [], 'cost': 0})
            targets = {effect['field'] for effect in rule['effects']}
            for field in sorted(fields):
                if kind == 'component':
                    property_id = declaration['properties'].get(field)
                    meta = definitions.get('properties', {}).get(property_id)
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
    if kind == 'component':
        for owner, components in sorted(state.get('components', {}).items()):
            for name in sorted(components.keys() & by_type.keys()):
                yield owner, name + '.', components[name], by_type[name]
    else:
        for key, obj in sorted(state['graph'][kind + 's'].items()):
            if obj['type'] in by_type:
                yield f'{kind}:{key}', '', obj['properties'], by_type[obj['type']]


def _property_changes(state, minutes):
    plans = _property_plans(state)
    budget, remaining = MAX_GRAPH_WORK, MAX_GRAPH_CHANGES
    for kind, by_type in plans.items():
        if not by_type:
            continue
        for actor, prefix, props, plan in _instances(state, kind, by_type):
            budget -= plan['cost']
            if budget < 0:
                raise ValueError('图规则计算量超限')
            bindings = {'event.minutes': minutes}
            for field, spec in plan['types'].items():
                old = props.get(field)
                try:
                    validate_value(spec, old)
                except ValueError as exc:
                    raise ValueError(f'{actor}.{prefix}{field}: {exc}') from exc
                bindings['properties.' + field] = _checked(old['current'] if spec['type'] == 'Resource' else old)
            for field, delta in _deltas(plan['effects'], bindings, 'properties.'):
                value = adjust_value(plan['types'][field], props[field], _checked(delta), clamp=True)
                if value != props[field]:
                    remaining -= 1
                    if remaining < 0:
                        raise ValueError('图规则变更数量超限')
                    if plan['types'][field]['type'] == 'Resource':
                        yield actor, prefix + field, props[field], 'current', _checked(value['current'])
                    else:
                        yield actor, prefix + field, props, field, _checked(value)


def settle(state, minutes, edits):
    """Stage all changes against pre-turn facts before writing to the working copy."""
    if not state.get('rulesets') or not minutes:
        return []
    changes = list(_character_changes(state, minutes, edits))
    changes.extend(_property_changes(state, minutes))
    effects = []
    for actor, field, target, key, value in changes:
        effects.append({'actor': actor, 'field': field, 'before': target[key], 'after': value})
        target[key] = value
    return effects
