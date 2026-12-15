"""Lower pinned story.graph/1 declarations into closed local graph effects."""

from collections import defaultdict
from dataclasses import dataclass, field
from functools import wraps
from graphlib import TopologicalSorter
import re


LIMIT = 2**53 - 1
MAX_DEPTH = 24
MAX_PROGRAMS, MAX_IR, MAX_SET = 256, 16384, 256
_NAME = re.compile(r'[a-zA-Z][a-zA-Z0-9_-]{0,63}')
_QUALIFIED = re.compile(r'[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*')
_OPS = {'add', 'sub', 'mul', 'min', 'max', 'eq', 'ne', 'lt', 'le', 'gt', 'ge', 'and', 'or', 'not'}
_MERGES = {'exclusive', 'sum', 'multiply', 'min', 'max', 'union', 'priority'}


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _api(func):
    @wraps(func)
    def call(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except (KeyError, TypeError, AttributeError, IndexError, RecursionError) as exc:
            raise ValueError(f'invalid graph program data: {exc}') from None
    return call


def _keys(obj, required, optional=''):
    _check(type(obj) is dict and set(required.split()) <= obj.keys() <= set((required+' '+optional).split()),
           f'expected {required} (optional: {optional})')


def _qualified(name):
    _check(type(name) is str and len(name) <= 81 and _QUALIFIED.fullmatch(name), 'expected qualified name')
    return name


def _name(name):
    _check(type(name) is str and _NAME.fullmatch(name), 'invalid property or variable name')
    return name


def _int(n):
    _check(type(n) is int and abs(n) <= LIMIT, 'expected exact integer or integer overflow')
    return n


def _bool(b):
    _check(type(b) is bool, 'expected boolean')
    return b


def _value(v):
    if type(v) is int:
        return _int(v)
    if type(v) is list:
        _check(len(v) <= MAX_SET and all(type(x) is str and len(x) <= 256 for x in v), 'invalid set')
    else:
        _check(type(v) is bool or (type(v) is str and len(v) <= 256), 'invalid property value')
    return v


@dataclass
class _Rule:
    id: str
    alias: str
    kind: str
    data: dict
    clock: str = ''
    trigger: str = ''
    event: str = ''
    watch: object = None
    transition: str = 'any'
    changes: list = field(default_factory=list)
    emits: list = field(default_factory=list)
    thresholds: list = field(default_factory=list)
    locals: dict = field(default_factory=dict)

    def key(self, path):
        alias, key = path.split('.', 1)
        _check(alias == self.alias, 'field must belong to selected node')
        return _name(key)


@dataclass
class _Change:
    key: str
    op: str
    value: object
    priority: int = 0
    minimum: int = -LIMIT
    maximum: int = LIMIT
    merge: str = 'exclusive'
    clamp_low: bool = False
    clamp_high: bool = False


def _get(path, rule, slots):
    """Resolve an expression path without exposing structural graph fields."""
    if path in rule.data.get('let', {}):
        return 'let', path
    if path in slots:
        return rule.alias, path
    alias, key = path.split('.', 1)
    if key not in slots:
        _name(key)
    return alias, key


def _direction(expr):
    return 'incoming' if 'incoming' in expr else 'outgoing'


def _projection(expr):
    return {'get': expr['field']} if 'field' in expr else expr['value']


def _compatible(a, b):
    # None indicates missing schema information, not a runtime null.
    _check(not a[0] or not b[0] or a[0] == b[0], 'incompatible expression types')
    _check(not a[1] or not b[1] or a[1] == b[1], 'incompatible units')
    return a[0] or b[0], a[1] or b[1]


_INT, _BOOL = (int, None), (bool, None)


class _Checker:
    """Check even unreachable branches, empty queries and currently unmatched rules."""

    def __init__(self, graph, providers):
        self.graph, self.providers = graph, providers
        self.types, self.stack, self.order = {}, set(), []
        self.size = 0

    def output(self, slot):
        if slot not in self.types:
            _check(slot not in self.stack, f'derived cycle: {slot}')
            self.stack.add(slot)
            rule = self.providers[slot]
            self.types[slot] = self.expr(rule, rule.data['derive'][slot])
            self.order.append(slot)
            self.stack.remove(slot)
        return self.types[slot]

    def prop(self, kind, key, edge=False):
        meta = self.graph.meta(kind, key, edge)
        typ = {'core.Integer': int, 'core.Boolean': bool, 'core.Text': str}.get(meta.get('type'))
        return typ, meta.get('unit')

    def expr(self, rule, expr, scope=None, depth=0):
        self.size += 1
        _check(depth <= MAX_DEPTH and self.size <= MAX_IR, 'expression budget exceeded')
        if type(expr) is not dict:
            return type(_value(expr)), None
        scope = scope or {rule.alias: rule.kind}

        def sub(arg, env=scope):
            return self.expr(rule, arg, env, depth+1)

        if 'get' in expr:
            _keys(expr, 'get')
            alias, key = _get(expr['get'], rule, self.providers)
            if alias == 'let':
                if key not in rule.locals:
                    ident = rule.id, key
                    _check(ident not in self.stack, f'let cycle: {key}')
                    self.stack.add(ident)
                    rule.locals[key] = sub(rule.data['let'][key], {rule.alias: rule.kind})
                    self.stack.remove(ident)
                return rule.locals[key]
            _check(alias in scope, f'unknown variable {alias}')
            if key in self.providers:
                _check(alias != 'edge' and scope[alias] in (None, self.providers[key].kind),
                       f'incompatible provider for {key}')
                return self.output(key)
            return self.prop(scope[alias], key, alias == 'edge')
        op = expr['op']
        if 'from' in expr:
            _check(op in ('sum', 'min', 'max', 'count_distinct', 'exists', 'not_exists'), 'unknown aggregation')
            _check(('incoming' in expr) != ('outgoing' in expr), 'expected one query direction')
            direction = _direction(expr)
            anchor = expr['from']
            _check(anchor in scope and anchor != 'edge', 'unbound query anchor')
            kind = _qualified(expr[direction])
            endpoints = self.graph.graph.get('edge_types', {}).get(kind, {})
            here = 'target' if direction == 'incoming' else 'source'
            _check(not scope[anchor] or endpoints.get(here, scope[anchor]) == scope[anchor], 'wrong query endpoint')
            env = dict(scope, edge=kind, source=endpoints.get('source'), target=endpoints.get('target'))
            env[here] = scope[anchor]
            _compatible(sub(expr.get('where', True), env), _BOOL)
            required = 'op from '+direction
            if op == 'count_distinct':
                _keys(expr, required+' by', 'where')
                _check(expr['by'] in ('source', 'target', 'edge'), 'invalid distinct key')
                return _INT
            if op in ('exists', 'not_exists'):
                _keys(expr, required, 'where')
                return _BOOL
            _keys(expr, required, 'where field value empty')
            _check(('field' in expr) != ('value' in expr), 'missing or ambiguous projection')
            typ = _compatible(sub(_projection(expr), env), _INT)
            if op == 'sum':
                _check('empty' not in expr, 'empty sum is zero')
            else:
                _check('empty' in expr, 'min/max require empty')
                _compatible(sub(expr['empty']), typ)
            return typ
        _keys(expr, 'op args')
        _check(op in _OPS or op == 'if', f'unknown operator {op}')
        args = expr['args']
        _check(type(args) is list and len(args) == {'if': 3, 'not': 1}.get(op, 2), 'invalid arity')
        types = [sub(arg) for arg in args]
        if op == 'if':
            _compatible(types[0], _BOOL)
            return _compatible(types[1], types[2])
        if op in ('not', 'and', 'or'):
            for typ in types:
                _compatible(typ, _BOOL)
            return _BOOL
        if op == 'mul':
            _check(not (types[0][1] and types[1][1]), 'multiplication needs a dimensionless factor')
        typ = _compatible(*types)
        if op in ('eq', 'ne'):
            return _BOOL
        typ = _compatible(typ, _INT)
        return _BOOL if op in ('lt', 'le', 'gt', 'ge') else typ


def _rate(rate):
    if type(rate) is str and re.fullmatch(r'-?[0-9]{1,16}/[0-9]{1,16}', rate):
        rate = dict(zip(('p', 'q'), map(int, rate.split('/'))))
    if type(rate) is dict and ('p' in rate or 'numerator' in rate):
        if 'p' in rate:
            _keys(rate, 'p q')
            p, q = rate['p'], rate['q']
        else:
            _keys(rate, 'numerator denominator')
            p, q = rate['numerator'], rate['denominator']
        _check(_int(q) > 0, 'rate denominator must be positive')
        return p, q
    return rate, 1


def _emit(item):
    if type(item) is str:
        item = {'type': item}
    _keys(item, 'type', 'decision reason after')
    _qualified(item['type'])
    if 'after' in item:
        _check(_int(item['after']) > 0, 'delay must be positive')
    if 'reason' in item:
        _check(type(item['reason']) is str and 0 < len(item['reason']) <= 256, 'invalid reason')
    _bool(item.get('decision', False))
    return item


def _effects(rule, checker):
    d = rule.data
    rule.clock = _qualified(d['clock'])
    trigger = d['trigger']
    params = d
    if type(trigger) is dict:
        _check(len(trigger) == 1 and trigger.keys() <= {'changed', 'event'} and
               not {'changed', 'event'} & d.keys(), 'ambiguous trigger')
        params, trigger = trigger, next(iter(trigger))
    _check(trigger in ('tick', 'changed', 'event'), 'invalid trigger')
    rule.trigger = trigger
    if trigger == 'event':
        rule.event = _qualified(params['event'])
    if trigger == 'changed':
        watch = params['changed']
        rule.watch = {'get': watch} if type(watch) is str else watch
        typ = checker.expr(rule, rule.watch)
        rule.transition = d.get('transition', 'any')
        _check(rule.transition in ('any', 'rises', 'falls'), 'unknown transition')
        if rule.transition != 'any':
            _compatible(typ, _BOOL)
    _check(('changed' not in d and 'transition' not in d or trigger == 'changed') and
           ('event' not in d or trigger == 'event'), 'trigger options do not match')
    _compatible(checker.expr(rule, d.get('when', True)), _BOOL)
    emits = d.get('emit', [])
    changes = d.get('changes', [])
    thresholds = d.get('thresholds', [])
    _check(type(thresholds) is list and len(thresholds) <= 64 and len(changes) <= 64 and
           (type(emits) is not list or len(emits) <= 64), 'effect budget exceeded')
    rule.emits = [_emit(e) for e in (emits if type(emits) is list else [emits])]
    if type(changes) is dict:
        changes = [{'field': path, 'op': 'set', 'value': expr} for path, expr in changes.items()]
    _check(type(changes) is list, 'invalid changes')
    for item in changes:
        _keys(item, 'field value', 'op priority')
        op = item.get('op', 'set')
        _check(op in ('set', 'add', 'multiply', 'union'), 'invalid change operation')
        key = rule.key(item['field'])
        typ = checker.expr(rule, item['value'])
        target = checker.prop(rule.kind, key)
        if op == 'multiply':
            _check(not typ[1], 'expected dimensionless multiplier')
            _compatible(target, _INT)
            _compatible(typ, _INT)
        else:
            _compatible(target, typ)
            if op != 'set':
                _compatible(typ, (list, None) if op == 'union' else _INT)
        rule.changes.append(_Change(key, op, item['value'], _int(item.get('priority', 0))))
    if 'evolution' in d:
        ev = d['evolution']
        _keys(ev, 'field op rate', 'minimum maximum')
        _check(trigger == 'tick' and ev['op'] == 'linear', 'expected tick linear evolution')
        key = rule.key(ev['field'])
        p, q = _rate(ev['rate'])
        _compatible(checker.prop(rule.kind, key), _compatible(checker.expr(rule, p), _INT))
        lo, hi = _int(ev.get('minimum', -LIMIT)), _int(ev.get('maximum', LIMIT))
        _check(lo <= hi, 'invalid evolution bounds')
        rule.changes.append(_Change(key, 'linear', (p, q), minimum=lo, maximum=hi,
                                    clamp_low='minimum' in ev, clamp_high='maximum' in ev))
    for spec in thresholds:
        _keys(spec, 'emit', 'crosses_up crosses_down field decision reason after')
        _check(('crosses_up' in spec) != ('crosses_down' in spec), 'expected one crossing')
        path = spec.get('field', d.get('evolution', {}).get('field'))
        key = rule.key(path)
        _compatible(checker.prop(rule.kind, key), _INT)
        up = 'crosses_up' in spec
        level = _int(spec['crosses_up' if up else 'crosses_down'])
        emit = spec['emit']
        if type(emit) is str:
            emit = {'type': emit}
        emit = _emit(emit | {k: spec[k] for k in ('decision', 'reason', 'after') if k in spec})
        rule.thresholds.append((key, up, level, emit))
    _check(rule.emits or rule.changes or rule.thresholds, 'empty effects')
    _check(len(rule.changes) + len(rule.emits) + len(rule.thresholds) <= 64, 'effect budget exceeded')
    _check(len({c.key for c in rule.changes}) == len(rule.changes), 'duplicate field write')


def _writers(rules, graph, slots):
    policies, writers = {}, defaultdict(list)
    instant = TopologicalSorter()
    for r in rules:
        if r.trigger == 'event' and r.data.get('when', True) is True:
            for emit in r.emits:
                if 'after' not in emit:
                    instant.add((r.clock, emit['type']), (r.clock, r.event))
        for path, strategy in r.data.get('merge', {}).items():
            key = r.key(path)
            group = r.clock, r.kind, key
            _check(strategy in _MERGES and policies.setdefault(group, strategy) == strategy,
                   f'{r.id}: conflicting merge policy {path}')
        for change in r.changes:
            writers[r.clock, r.kind, change.key].append((r, change))
    instant.prepare()  # rejects unconditional instantaneous event cycles
    for group, entries in writers.items():
        clock, kind, key = group
        meta = graph.meta(kind, key)
        _check(not any(meta.get(k) for k in ('readonly', 'managed', 'protected')) and
               all(f'{r.alias}.{key}' not in slots for r, _ in entries), f'read-only field {kind}.{key}')
        policy = policies.get(group, meta.get('merge', 'exclusive'))
        _check(policy in _MERGES and meta.get('merge', policy) == policy, 'conflicting field policy')
        pulses = set()
        for r, c in entries:
            c.merge = policy
            if policy == 'exclusive':
                if r.trigger != 'changed':
                    pulse = r.trigger, r.event
                    _check(pulse not in pulses, f'{r.id}: exclusive conflict {clock} {kind}.{key}')
                    pulses.add(pulse)
            else:
                allowed = {'sum': ('add', 'linear'), 'multiply': ('multiply',),
                           'union': ('set', 'union')}.get(policy, ('set',))
                _check(c.op in allowed, f'{r.id}: incompatible {policy} write {key}')
            if c.op == 'linear' and policy == 'sum':
                _check(not {'minimum', 'maximum'} & r.data['evolution'].keys(), 'cannot sum clamped rates')


@dataclass(frozen=True)
class Rule:
    id: str
    alias: str
    kind: str
    clock: str
    trigger: str
    event: str
    watch: object
    transition: str
    guard: object
    locals: dict
    outputs: dict
    changes: tuple
    emits: tuple
    thresholds: tuple


def _lower(rule, providers):
    def lower(expr):
        if type(expr) is not dict:
            return expr.copy() if type(expr) is list else expr
        if 'get' in expr:
            return ('read', *_get(expr['get'], rule, providers))
        op = expr['op']
        if 'from' in expr:
            direction = _direction(expr)
            value = lower(_projection(expr)) if op in ('min', 'max', 'sum') else None
            return ('query', op, expr['from'], direction, expr[direction], lower(expr.get('where', True)),
                    expr.get('by'), value, lower(expr.get('empty')))
        args = tuple(map(lower, expr['args']))
        if op == 'if':
            return ('branch', *args)
        # Scalar instructions have local operands, never structural graph paths.
        opcode = {'le': 'lte', 'ge': 'gte', 'ne': 'eq'}.get(op, op)
        ast = dict(op=opcode, args=[{'field': f'f{i}'} for i in range(len(args))])
        if op == 'ne':
            ast = dict(op='not', args=[ast])
        return ('scalar', ast, args)

    data = rule.data
    locals_ = {k: lower(v) for k, v in data.get('let', {}).items()}
    outputs = {k: lower(v) for k, v in data.get('derive', {}).items() if providers[k] is rule}
    for change in rule.changes:
        if change.op == 'linear':
            p, q = change.value
            change.value = lower(p), q
        else:
            change.value = lower(change.value)
    return Rule(rule.id, rule.alias, rule.kind, rule.clock, rule.trigger, rule.event,
                lower(rule.watch), rule.transition, lower(data.get('when', True)), locals_, outputs,
                tuple(rule.changes), tuple(rule.emits), tuple(rule.thresholds))


class Plan:
    def __init__(self, programs, bindings, graph):
        _check(type(programs) is dict and len(programs) <= MAX_PROGRAMS, 'program budget exceeded')
        _check(type(bindings) is dict and len(bindings) <= MAX_IR, 'invalid bindings')
        self.rules, self.providers = [], {}
        outputs = set()
        all_rules = []
        for name, data in sorted(programs.items()):
            _qualified(name)
            _check(data['ir'] == 'story.graph/1' and type(data['select']) is dict and len(data['select']) == 1,
                   f'{name}: expected story.graph/1 and one selected node')
            alias, kind = next(iter(data['select'].items()))
            _check(_name(alias) not in ('source', 'target', 'edge', 'let'), 'reserved alias')
            r = _Rule(name, alias, _qualified(kind), data)
            all_rules.append(r)
            for section in ('derive', 'let', 'merge'):
                fields = data.get(section, {})
                _check(type(fields) is dict and len(fields) <= 128, f'{name}: invalid {section}')
            for var in data.get('let', {}):
                _check(_name(var) != alias, 'duplicate variable')
            if 'derive' in data:
                _keys(data, 'ir select derive', 'let')
                _check(type(data['derive']) is dict and data['derive'], 'empty derive')
                for slot in data['derive']:
                    outputs.add(_qualified(slot))
                    if bindings.get(slot) == name:
                        self.providers[slot] = r
            else:
                _keys(data, 'ir select trigger clock',
                      'let when event changed transition changes emit merge evolution thresholds')
                self.rules.append(r)
        _check(self.providers.keys() == bindings.keys() == outputs, 'missing or invalid derived binding')
        checker = _Checker(graph, self.providers)
        for r in all_rules:
            try:
                for var in r.data.get('let', {}):
                    checker.expr(r, {'get': var})
                for slot, expr in r.data.get('derive', {}).items():
                    if self.providers[slot] is r:
                        checker.output(slot)
                    else:
                        checker.expr(r, expr)
                if 'trigger' in r.data:
                    _effects(r, checker)
            except ValueError as exc:
                raise ValueError(f'{r.id}: {exc}') from None
        self.order = checker.order
        _writers(self.rules, graph, outputs)
        compiled = {r.id: _lower(r, self.providers) for r in all_rules}
        self.rules = tuple(compiled[r.id] for r in self.rules)
        self.providers = {k: compiled[r.id] for k, r in self.providers.items()}

