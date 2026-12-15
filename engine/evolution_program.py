"""Bounded story.graph/1 evaluator. See EVOLUTION_PROGRAM.md for the IR."""

from collections import defaultdict
from dataclasses import dataclass, field
from functools import wraps
from graphlib import TopologicalSorter
from hashlib import sha256
import json
from math import gcd, prod
import operator
import re
from typing import NamedTuple


LIMIT = 2**53 - 1
MAX_WORK, MAX_WRITES, MAX_EVENTS = 1_000_000, 100_000, 8192
MAX_DELTA, MAX_FANOUT, MAX_DEPTH = 64, 1024, 24
MAX_PROGRAMS, MAX_IR, MAX_SET = 256, 16384, 256
_NAME = re.compile(r'[a-zA-Z][a-zA-Z0-9_-]{0,63}')
_QUALIFIED = re.compile(r'[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*')
_OPS = {'add': operator.add, 'sub': operator.sub, 'mul': operator.mul,
        'min': min, 'max': max, 'eq': operator.eq, 'ne': operator.ne,
        'lt': operator.lt, 'le': operator.le, 'gt': operator.gt, 'ge': operator.ge,
        'and': operator.and_, 'or': operator.or_, 'not': operator.not_}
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


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return sha256(_encode(value).encode()).hexdigest()


def _generation(node):
    gen = node.get('generation', 0)
    _check(type(gen) is str and 0 < len(gen) <= 128 or _int(gen) >= 0, 'invalid generation')
    return gen


class _Graph:
    """Immutable adjacency and private, replace-only property values for one scope."""

    def __init__(self, graph, owners=None, clock=None):
        _check(graph.get('complete', True) is True and graph.get('authorized', True) is True,
               'incomplete or unauthorized graph')
        nodes, edges = graph['nodes'], graph['edges']
        _check(type(nodes) is dict and type(edges) is dict and len(nodes) <= 4096 and len(edges) <= 16384,
               'graph budget exceeded')
        self.graph, self.work = graph, 0
        self.nodes, self.props = {}, {}
        self.by_type, self.adj = defaultdict(list), defaultdict(list)
        for key, node in sorted(nodes.items()):
            if owners is not None and owners.get(key) != clock:
                continue
            if not _bool(node.get('enabled', True)):
                continue
            _check(type(key) is str and 0 < len(key) <= 128 and ':' not in key, 'invalid node id')
            _check(node.get('authorized', True) is True, 'unauthorized node')
            _generation(node)
            self.by_type[_qualified(node['type'])].append(key)
            self.nodes[key] = node
            props = node.get('properties', {})
            _check(type(props) is dict and len(props) <= 256, 'invalid or oversized node properties')
            self.props[key] = props.copy()
        for key, edge in sorted(edges.items()):
            src, dst = edge['source'], edge['target']
            if not (src.startswith('node:') and dst.startswith('node:')):
                continue
            src, dst = src[5:], dst[5:]
            if src not in self.nodes or dst not in self.nodes:
                continue
            if not _bool(edge.get('enabled', True)):
                continue
            if any(edge.get(end+'_generation', _generation(self.nodes[n])) != _generation(self.nodes[n])
                   for end, n in [('source', src), ('target', dst)]):
                continue
            _check(edge.get('authorized', True) is True, 'unauthorized edge')
            kind = _qualified(edge['type'])
            row = {'source': src, 'target': dst, 'edge': key}
            self.adj[src, 'outgoing', kind].append(row)
            self.adj[dst, 'incoming', kind].append(row)

    def spend(self, n=1):
        self.work += n
        _check(self.work <= MAX_WORK, 'work budget exceeded')

    def meta(self, kind, key, edge=False):
        types = self.graph.get('edge_types' if edge else 'node_types', {})
        fields = types.get(kind, {}).get('fields')
        if fields is None:
            return {}
        _check(key in fields, f'undeclared property {kind}.{key}')
        meta = fields[key]
        _check(meta.get('authorized', True) is True and meta.get('audience') not in ('hidden', 'self', 'private'),
               f'non-public field {kind}.{key}')
        return meta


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


class _Frame:
    """One rule binding in a single immutable delta snapshot."""

    def __init__(self, graph, derived, rule, node):
        self.graph, self.derived, self.rule = graph, derived, rule
        self.env, self.locals = {rule.alias: node}, {}

    def eval(self, expr, env=None):
        self.graph.spend()
        if type(expr) is not dict:
            return expr
        env = env or self.env
        if 'get' in expr:
            alias, key = _get(expr['get'], self.rule, self.derived.providers)
            if alias == 'let':
                if key not in self.locals:
                    self.locals[key] = self.eval(self.rule.data['let'][key])
                return self.locals[key]
            node = env[alias]
            if key in self.derived.providers:
                return self.derived.read(key, node)
            props = (self.graph.graph['edges'][node]['properties'] if alias == 'edge'
                     else self.graph.props[node])
            if alias in ('source', 'target'):
                self.graph.meta(self.graph.nodes[node]['type'], key)
            _check(key in props, f'missing property {expr["get"]}')
            return _value(props[key])
        if 'from' in expr:
            return self.aggregate(expr, env)
        op, args = expr['op'], expr['args']
        a = self.eval(args[0], env)
        if op == 'if':
            return self.eval(args[1] if _bool(a) else args[2], env)
        if op == 'not':
            return not _bool(a)
        b = self.eval(args[1], env)
        if op in ('eq', 'ne'):
            _check(type(a) is type(b), 'incompatible comparison')
            return _OPS[op](a, b)
        if op in ('and', 'or'):
            return _OPS[op](_bool(a), _bool(b))
        return _value(_OPS[op](_int(a), _int(b)))

    def aggregate(self, expr, env):
        direction, op = _direction(expr), expr['op']
        rows = self.graph.adj.get((env[expr['from']], direction, expr[direction]), ())
        distinct, values = set(), []
        for row in rows:
            self.graph.spend()
            local = env | row
            if 'where' in expr and not _bool(self.eval(expr['where'], local)):
                continue
            if op == 'count_distinct':
                distinct.add(row[expr['by']])  # one active generation per id
            elif op in ('exists', 'not_exists'):
                return op == 'exists'
            else:
                values.append(_int(self.eval(_projection(expr), local)))
        if op == 'count_distinct':
            return len(distinct)
        if op in ('exists', 'not_exists'):
            return op == 'not_exists'
        if op == 'sum':
            return _int(sum(values))
        return _OPS[op](values) if values else _int(self.eval(expr['empty'], env))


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
        rule.changes.append(_Change(key, 'linear', (p, q), minimum=lo, maximum=hi))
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


class _Plan:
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

    def values(self, graph):
        values = _Derived(graph, self.providers)
        for slot in self.order:
            for node in graph.by_type[self.providers[slot].kind]:
                values.read(slot, node)
        return values.cache


class _Derived:
    """Demand-driven per-delta cache; a write invalidates the entire view."""

    def __init__(self, graph, providers):
        self.graph, self.providers = graph, providers
        self.cache = defaultdict(dict)

    def read(self, slot, node):
        rows = self.cache[slot]
        if node not in rows:
            rule = self.providers[slot]
            _check(self.graph.nodes[node]['type'] == rule.kind, f'incompatible slot {slot}')
            rows[node] = _Frame(self.graph, self, rule, node).eval(rule.data['derive'][slot])
        return rows[node]


@_api
def validate(programs, bindings, graph):
    """Check declarations, binding dependencies and the supplied initial projection."""
    scope = _Graph(graph)
    plan = _Plan(programs, bindings, scope)
    plan.values(scope)


@_api
def derive(programs, bindings, graph):
    """Evaluate active slots on an already authorized, complete graph without writing it."""
    scope = _Graph(graph)
    values = _Plan(programs, bindings, scope).values(scope)
    out = {}
    for slot, rows in values.items():
        for node, value in rows.items():
            out.setdefault(node, {})[slot] = value.copy() if type(value) is list else value
    return out


def _merge(old, writes):
    """Return the final value and any priority losers (never break ties by order)."""
    policy = writes[0][0].merge
    losers = set()
    values = [v for _, v, _ in writes]
    if policy == 'exclusive':
        _check(len(writes) == 1, 'exclusive write conflict')
        policy = {'add': 'sum', 'linear': 'sum', 'multiply': 'multiply', 'union': 'union'}.get(
            writes[0][0].op, 'set')
    if policy == 'sum':
        # A bulk linear displacement can exceed LIMIT between two valid endpoints.
        value = _int(old) + sum(v if c.op == 'linear' else _int(v) for c, v, _ in writes)
    elif policy == 'multiply':
        value = _int(old) * prod(map(_int, values))
    elif policy in ('min', 'max'):
        value = _OPS[policy](map(_int, values))
    elif policy == 'union':
        _check(all(type(v) is list for v in values), 'union expects sets')
        value = sorted(set().union(*values))
    elif policy == 'priority':
        best = max(c.priority for c, _, _ in writes)
        winners = [v for c, v, _ in writes if c.priority == best]
        value = winners[0]
        _check(all(type(v) is type(value) and v == value for v in winners), 'priority tie')
        losers = {site for c, _, site in writes if c.priority != best}
    else:
        value = values[0]
    _check(type(value) is type(old), 'property type mismatch')
    return _value(value), losers


def _flow(remainders, ident, change, numerator):
    """Convert the saved fraction into the new reduced denominator, exactly."""
    q = change.value[1]
    factor = gcd(abs(numerator), q)
    p, q = numerator // factor, q // factor
    key = _encode([*ident, change.key, 1 if p > 0 else -1])
    rem, denom = remainders.get(key, (0, 1))
    _check(0 <= _int(rem) < _int(denom) and (rem*q) % denom == 0, 'inexact rate remainder')
    return key, p, q, rem*q // denom


def _linear(remainders, ident, rule, change, old, numerator, ticks):
    _check(change.minimum <= _int(old) <= change.maximum, 'invalid linear initial value')
    if not numerator:
        return 0
    key, p, q, rem = _flow(remainders, ident, change, numerator)
    amount, rem = divmod(rem + ticks * abs(p), q)
    ev = rule.data['evolution']
    if ('minimum' in ev and p < 0) or ('maximum' in ev and p > 0):
        room = old - change.minimum if p < 0 else change.maximum - old
        if amount >= room:
            amount, rem = room, 0
    if rem:
        remainders[key] = [rem, q]
    else:
        remainders.pop(key, None)
    return amount if p > 0 else -amount


class _Cause(NamedTuple):
    parents: tuple = ()
    change: str = ''


class _Run:
    def __init__(self, runtime, graph, clock):
        self.clock, self.now = clock, _int(runtime['times'][clock])
        self.graph = _Graph(graph, runtime['owners'], clock)
        self.plan = _Plan(runtime['programs'], runtime['bindings'], self.graph)
        self.rules = [r for r in self.plan.rules if r.clock == clock and self.graph.by_type[r.kind]]
        self.ticks, self.watchers = [], []
        self.handlers = defaultdict(list)
        self.remainders = runtime.get('program_remainders', {}).get(clock, {}).copy()
        _check(type(self.remainders) is dict, 'invalid rate state')
        self.pending = defaultdict(list)
        self.events, self.writes, self.dirty = [], 0, set()
        self.queued = 0
        for event in runtime.get('program_pending', {}).get(clock, []):
            _check(_int(event['at']) > self.now and event['clock'] == clock, 'stale queued event')
            self.pending[event['at']].append(event)
            self.queued += 1
        _check(self.queued <= MAX_EVENTS, 'queue budget exceeded')
        for rule in self.rules:
            for node in self.graph.by_type[rule.kind]:
                self.graph.spend()
                if rule.trigger == 'tick':
                    self.ticks.append((rule, node))
                elif rule.trigger == 'event':
                    self.handlers[rule.event].append((rule, node))
                else:
                    self.watchers.append((rule, node))
        self.bulk = self.can_skip()
        self.watched = runtime.get('program_watches', {}).get(clock, {})
        _check(type(self.watched) is dict, 'invalid watch state')

    def ident(self, rule, node):
        return rule.id, node, _generation(self.graph.nodes[node])

    def can_skip(self):
        # Only autonomous, disjoint constant flows have no observable intermediate work.
        if self.watchers:
            return False
        fields = set()
        for r, node in self.ticks:
            if r.emits or r.data.get('when', True) is not True or len(r.changes) != 1:
                return False
            c = r.changes[0]
            if c.op != 'linear' or type(c.value[0]) is not int or (node, c.key) in fields:
                return False
            if any(key != c.key for key, *_ in r.thresholds):
                return False
            fields.add((node, c.key))
        return True

    def quiet_ticks(self, until):
        """Length of a provably silent prefix, excluding the first boundary tick."""
        if not self.bulk:
            return 0
        self.graph.spend(len(self.pending))
        span = min(until - self.now, min(self.pending, default=until+1) - self.now - 1)
        for r, node in self.ticks:
            self.graph.spend(1 + len(r.thresholds))
            c = r.changes[0]
            if not c.value[0]:
                continue
            old = _int(self.graph.props[node][c.key])
            _, p, q, rem = _flow(self.remainders, self.ident(r, node), c, c.value[0])
            for key, up, level, _ in r.thresholds:
                if (up and p > 0 and old < level <= c.maximum or
                        not up and p < 0 and old > level >= c.minimum):
                    # rem + n*abs(p) < distance*q
                    span = min(span, (abs(old-level)*q - rem - 1) // abs(p))
        return span

    def observe(self, derived, cause):
        fired, current = [], {}
        for r, node in self.watchers:
            key = _encode(self.ident(r, node))
            value = _Frame(self.graph, derived, r, node).eval(r.watch)
            previous = self.watched.get(key, value)
            current[key] = value.copy() if type(value) is list else value
            if r.transition != 'any':
                _bool(previous)
                _bool(value)
            if previous != value and (r.transition == 'any' or value == (r.transition == 'rises')):
                fact = _digest([key, previous, value, cause.change])
                fired.append((r, node, _Cause(cause.parents, fact)))
        self.watched = current
        return fired

    def emit(self, rule, node, item, site, cause, produced):
        at = _int(self.now + item.get('after', 0))
        ident = self.ident(rule, node)
        event = {'type': item['type'], 'at': at, 'clock': self.clock, 'source': 'node:'+node,
                 'program': rule.id, 'generation': ident[2],
                 'id': _digest([self.clock, self.now, ident, site, cause])}
        if cause.parents:
            self.graph.spend(len(cause.parents))
            event['parents'] = list(cause.parents)
        if item.get('decision'):
            event.update(decision=True, reason=item.get('reason', item['type']))
        if at == self.now:
            produced.append(event)
        else:
            self.pending[at].append(event)
            self.queued += 1
        _check(len(produced) + len(self.events) + self.queued <= MAX_EVENTS, 'event budget exceeded')

    def batch(self, jobs, derived, ticks=1):
        proposals, effects = defaultdict(list), []
        for rule, node, cause in jobs:
            self.graph.spend()
            frame = _Frame(self.graph, derived, rule, node)
            if not _bool(frame.eval(rule.data.get('when', True))):
                continue
            site = len(effects)
            effects.append((rule, node, cause))
            for c in rule.changes:
                self.writes += 1
                _check(self.writes <= MAX_WRITES, 'write budget exceeded')
                old = _value(self.graph.props[node][c.key])
                if c.op == 'linear':
                    p = _int(frame.eval(c.value[0]))
                    value = _linear(self.remainders, self.ident(rule, node), rule, c, old, p, ticks)
                else:
                    value = frame.eval(c.value)
                proposals[node, c.key].append((c, value, site))
        previous, losers = {}, set()
        for (node, key), writes in proposals.items():
            props = self.graph.props[node]
            value, lost = _merge(props[key], writes)
            losers.update(lost)
            if props[key] != value:
                previous[node, key] = props[key]
                props[key] = value
                self.dirty.add((node, key))
        produced, causes = [], []
        for site, (r, node, cause) in enumerate(effects):
            if site in losers:
                continue
            if self.watchers and any((node, c.key) in previous for c in r.changes):
                causes.append((self.ident(r, node), cause))
            for i, item in enumerate(r.emits):
                self.emit(r, node, item, ('emit', i), cause, produced)
            for i, (key, up, level, item) in enumerate(r.thresholds):
                self.graph.spend()
                new = _int(self.graph.props[node][key])
                old = previous.get((node, key), new)
                if (up and old < level <= new) or (not up and old > level >= new):
                    self.emit(r, node, item, ('threshold', i), cause, produced)
        parents = tuple(dict.fromkeys(p for _, cause in causes for p in cause.parents))
        return bool(previous), produced, _Cause(parents, _digest(causes) if causes else '')

    def tick(self):
        self.now += 1
        due = self.pending.pop(self.now, [])
        self.queued -= len(due)
        incoming = [e for e in due if e['source'][5:] in self.graph.nodes and
                    _generation(self.graph.nodes[e['source'][5:]]) == e['generation']]
        self.events.extend(incoming)
        return self.react(incoming, pulse=True)

    def react(self, incoming, *, pulse=False):
        decision = any(e.get('decision') for e in incoming)
        derived = _Derived(self.graph, self.plan.providers)
        jobs = [(r, n, _Cause()) for r, n in self.ticks] if pulse else []
        jobs += self.observe(derived, _Cause())
        seen = set()
        for delta in range(MAX_DELTA):
            for event in incoming:
                for r, node in self.handlers.get(event['type'], ()):
                    self.graph.spend()
                    jobs.append((r, node, _Cause((event['id'],))))
                    _check(len(jobs) <= MAX_FANOUT, 'trigger fanout exceeded')
            if not jobs:
                return decision
            jobs.sort(key=lambda job: (job[0].id, job[1]))
            if delta:
                self.graph.spend(len(self.graph.props) + len(jobs))
                state = _digest([self.graph.props, [(r.id, n) for r, n, _ in jobs]])
                _check(state not in seen, f'oscillation at delta {delta}')
                seen.add(state)
            changed, incoming, cause = self.batch(jobs, derived)
            _check(len(incoming) <= MAX_FANOUT, 'event fanout exceeded')
            self.events.extend(incoming)
            decision |= any(e.get('decision') for e in incoming)
            jobs = []
            if changed:
                derived = _Derived(self.graph, self.plan.providers)
                jobs = self.observe(derived, cause)
            if not jobs and not incoming:
                return decision
        raise ValueError('delta budget exceeded')

    def advance(self, until, reference):
        _check(0 <= self.now <= _int(until), 'clock cannot move backwards')
        while self.now < until:
            self.graph.spend()
            span = 0 if reference else self.quiet_ticks(until)
            if span:
                self.now += span
                if self.ticks:
                    self.batch([(r, n, _Cause()) for r, n in self.ticks], _Derived(self.graph, self.plan.providers), span)
            elif self.tick():
                break

    def publish(self, runtime):
        pending = [e for at in sorted(self.pending) for e in self.pending[at]]
        for key, value in [('program_pending', pending), ('program_remainders', self.remainders),
                           ('program_watches', self.watched)]:
            if value:
                runtime.setdefault(key, {})[self.clock] = value
            elif key in runtime:
                runtime[key].pop(self.clock, None)
                if not runtime[key]:
                    del runtime[key]
        for node, key in self.dirty:
            value = self.graph.props[node][key]
            self.graph.nodes[node]['properties'][key] = value.copy() if type(value) is list else value
        runtime['times'][self.clock] = self.now


@_api
def react(runtime, graph, clock, incoming):
    """Apply immediate consequences of trusted, already settled actions, without a pulse."""
    run = _Run(runtime, graph, clock)
    run.react(incoming)
    run.publish(runtime)
    return run.events


@_api
def advance(runtime, graph, clock, until, *, reference=False):
    """Settle (times[clock], until] or through the first stable decision, atomically."""
    _qualified(clock)
    _check(type(runtime['owners']) is dict and type(runtime['times']) is dict, 'missing clock scope')
    run = _Run(runtime, graph, clock)
    try:
        run.advance(until, _bool(reference))
    except ValueError as exc:
        raise ValueError(f'{clock} at {run.now}: {exc}') from None
    run.publish(runtime)
    return run.events
