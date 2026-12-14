"""Story Rules v1 interpreter and the adapter for the engine's native LocatedIn edge."""
from collections import defaultdict
import hashlib
import json
import operator

from rule_ir import LIMIT, TARGETS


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


def evaluate(packs, bindings):
    """One actor, validated packs, immutable facts. The portable test vectors use this boundary."""
    changes = defaultdict(int)
    if bindings['event.minutes'] == 0:
        return {}
    for pack in packs:
        for rule in pack['rules']:
            for effect in rule['effects']:
                field = effect['field']
                if bindings['person.' + field] is None or _eval(effect['when'], bindings) is not True:
                    continue
                delta = _eval(effect['value'], bindings)
                if delta is not None:
                    changes[field] += delta
    result = {}
    for field, delta in sorted(changes.items()):
        old = _checked(bindings['person.' + field])
        cap = _checked(bindings['person.body.stamina.capacity']) if field == 'body.stamina.current' else 100
        new = max(0, min(cap, old + _checked(delta)))
        if new != old:
            result[field] = new
    return result


def _slot(body, field):
    return (body['stamina'], 'current') if field == 'body.stamina.current' else (body, field.split('.')[1])


def settle(state, minutes, edits):
    """Only the working copy is modified. Never traverse arbitrary paths supplied by a rule."""
    packs = state.get('rulesets')
    if not packs or not minutes:
        return []
    effects = []
    for who, person in sorted(state['characters'].items()):
        body = person['body']
        # The native LocatedIn edge is derived from spatial.scene; no global graph scan needed.
        room = state['scenes'][person['spatial']['scene']]['environment'] or {}
        bindings = {'event.minutes': minutes, 'person.posture': person['posture'],
                    'person.body.stamina.capacity': body['stamina']['capacity'],
                    'room.temperature': room.get('temperature'), 'room.humidity': room.get('humidity')}
        for field in TARGETS:
            source, key = _slot(body, field)
            bindings['person.' + field] = source[key]
        manual = edits.get(who, {}).get('body', {})
        for field, value in evaluate(packs, bindings).items():
            target, key = _slot(body, field)
            patch = manual.get('stamina', {}) if field == 'body.stamina.current' else manual
            if key in patch:
                raise ValueError(f'规则已结算 {who}.{field}，请勿重复修改')
            effects.append({'actor': who, 'field': field, 'before': target[key], 'after': value})
            target[key] = value
    return effects
