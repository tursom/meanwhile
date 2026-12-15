"""Clock-local graph effects on a private selection. No native graph or ledger access."""

from collections import defaultdict
from hashlib import sha256
import json
from math import gcd, prod
from typing import NamedTuple

from compiler import expressions
from compiler.evolution import LIMIT, Plan, _api, _bool, _check, _int, _qualified, _value
from compiler.evolution_scopes import topology
from . import metrics
from .capabilities import Authority
from .reducers import reduce_values
from .runtime import Runtime

MAX_WORK, MAX_WRITES, MAX_EVENTS = 1_000_000, 100_000, 8192
MAX_DELTA, MAX_FANOUT = 64, 1024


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

    def __init__(self, graph):
        _check(graph.get('complete', True) is True and graph.get('authorized', True) is True,
               'incomplete or unauthorized graph')
        nodes, edges = graph['nodes'], graph['edges']
        _check(type(nodes) is dict and type(edges) is dict and len(nodes) <= 4096 and len(edges) <= 16384,
               'graph budget exceeded')
        self.graph, self.work = graph, 0
        self.nodes, self.props = {}, {}
        self.by_type, self.adj = defaultdict(list), defaultdict(list)
        for key, node in sorted(nodes.items()):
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


class _Frame:
    """One rule binding in a single immutable delta snapshot."""

    def __init__(self, graph, derived, rule, node):
        self.graph, self.derived, self.rule = graph, derived, rule
        self.env, self.locals = {rule.alias: node}, {}

    def eval(self, expr, env=None):
        self.graph.spend()
        if type(expr) is not tuple:
            return expr
        env = env or self.env
        if expr[0] == 'read':
            _, alias, key = expr
            if alias == 'let':
                if key not in self.locals:
                    self.locals[key] = self.eval(self.rule.locals[key])
                return self.locals[key]
            node = env[alias]
            if key in self.derived.providers:
                return self.derived.read(key, node)
            props = (self.graph.graph['edges'][node]['properties'] if alias == 'edge'
                     else self.graph.props[node])
            if alias in ('source', 'target'):
                self.graph.meta(self.graph.nodes[node]['type'], key)
            _check(key in props, f'missing property {alias}.{key}')
            return _value(props[key])
        if expr[0] == 'query':
            return self.aggregate(expr, env)
        if expr[0] == 'branch':
            return self.eval(expr[2] if _bool(self.eval(expr[1], env)) else expr[3], env)
        _, ast, args = expr
        frame = {f'f{i}': self.eval(arg, env) for i, arg in enumerate(args)}
        if type(frame['f0']) in (list, str):
            # Text and sets support only equality; kernel scalars are numeric.
            _check(type(frame['f0']) is type(frame.get('f1')) and
                   (ast['op'] == 'eq' or ast['op'] == 'not' and ast['args'][0].get('op') == 'eq'),
                   'incompatible comparison')
            frame = {'f0': frame['f0'] == frame['f1'], 'f1': True}
        return _value(expressions.evaluate(ast, frame))

    def aggregate(self, expr, env):
        _, op, anchor, direction, kind, where, by, project, empty = expr
        rows = self.graph.adj.get((env[anchor], direction, kind), ())
        distinct, values = set(), []
        for row in rows:
            self.graph.spend()
            local = env | row
            if where is not True and not _bool(self.eval(where, local)):
                continue
            if op == 'count_distinct':
                distinct.add(row[by])  # one active generation per id
            elif op in ('exists', 'not_exists'):
                return op == 'exists'
            else:
                values.append(_int(self.eval(project, local)))
        if op == 'count_distinct':
            return len(distinct)
        if op in ('exists', 'not_exists'):
            return op == 'not_exists'
        if op != 'sum' and not values:
            return _int(self.eval(empty, env))
        return _int(reduce_values(op, values, **({} if op == 'sum' else {'fallback': 0})))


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
            rows[node] = _Frame(self.graph, self, rule, node).eval(rule.outputs[slot])
        return rows[node]


@_api
def validate(programs, bindings, graph):
    """Check declarations, binding dependencies and the supplied initial projection."""
    derive(programs, bindings, graph)


@_api
def derive(programs, bindings, graph):
    """Evaluate active slots on an already authorized, complete graph without writing it."""
    scope = _Graph(graph)
    plan = Plan(programs, bindings, scope)
    values = _Derived(scope, plan.providers)
    out = {}
    for slot in plan.order:
        for node in scope.by_type[plan.providers[slot].kind]:
            value = values.read(slot, node)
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
        value = reduce_values('sum', [_int(old), *(v if c.op == 'linear' else _int(v) for c, v, _ in writes)])
    elif policy == 'multiply':
        value = _int(old) * prod(map(_int, values))
    elif policy in ('min', 'max'):
        value = reduce_values(policy, values, fallback=0)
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


def _linear(remainders, ident, change, old, numerator, ticks):
    _check(change.minimum <= _int(old) <= change.maximum, 'invalid linear initial value')
    if not numerator:
        return 0
    key, p, q, rem = _flow(remainders, ident, change, numerator)
    amount, rem = divmod(rem + ticks * abs(p), q)
    if (change.clamp_low and p < 0) or (change.clamp_high and p > 0):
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


class _Settlement:
    def __init__(self, data, program, now):
        self.clock = clock = program['clock']
        self.now = _int(now)
        self.graph = _Graph(data['graph'])
        self.plan = Plan(program['programs'], program['bindings'], self.graph)
        self.rules = [r for r in self.plan.rules if r.clock == clock and self.graph.by_type[r.kind]]
        self.ticks, self.watchers = [], []
        self.handlers = defaultdict(list)
        self.remainders = data.get('program_remainders', {}).copy()
        _check(type(self.remainders) is dict, 'invalid rate state')
        self.pending = defaultdict(list)
        self.events, self.writes, self.dirty = [], 0, set()
        self.queued = 0
        for event in data.get('program_pending', []):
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
        self.watched = data.get('program_watches', {})
        _check(type(self.watched) is dict, 'invalid watch state')

    def ident(self, rule, node):
        return rule.id, node, _generation(self.graph.nodes[node])

    def can_skip(self):
        # Only autonomous, disjoint constant flows have no observable intermediate work.
        if self.watchers:
            return False
        fields = set()
        for r, node in self.ticks:
            if r.emits or r.guard is not True or len(r.changes) != 1:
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
            if not _bool(frame.eval(rule.guard)):
                continue
            site = len(effects)
            effects.append((rule, node, cause))
            for c in rule.changes:
                self.writes += 1
                _check(self.writes <= MAX_WRITES, 'write budget exceeded')
                old = _value(self.graph.props[node][c.key])
                if c.op == 'linear':
                    p = _int(frame.eval(c.value[0]))
                    value = _linear(self.remainders, self.ident(rule, node), c, old, p, ticks)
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

    def result(self):
        pending = [e for at in sorted(self.pending) for e in self.pending[at]]
        return dict(program_pending=pending, program_remainders=self.remainders, program_watches=self.watched,
                    writes=[[n, k, self.graph.props[n][k]] for n, k in sorted(self.dirty)])


_FACTS = ('program_pending', 'program_remainders', 'program_watches')


@_api
def execute(local, scope, program):
    """Kernel program entry. A selector contains only the owning clock's projection."""
    _check(program.keys() == {'op', 'selector', 'counter', 'clock', 'programs', 'bindings', 'until', 'incoming', 'reference'},
           'invalid evolution program')
    data = local['selections'][program['selector']]
    clock = _qualified(program['clock'])
    _check(data['scope'] == scope and data['clock'] == clock, 'wrong evolution scope')
    counter = program['counter']
    start = local['metrics']['current'][counter['id']]
    run = _Settlement(data, program, start)
    if program['incoming'] is not None:
        run.react(program['incoming'])
    else:
        try:
            run.advance(program['until'], _bool(program['reference']))
        except ValueError as exc:
            raise ValueError(f'{clock} at {run.now}: {exc}') from None
    # This host blueprint has one independent Counter with no subscriptions.
    # Only the settled prefix is advanced, never the unobserved requested tail.
    metrics.advance(dict(metrics=[counter], rules=[]), local['metrics'], local['fields'],
                    counter['id'], run.now - start)
    local['selections'][program['selector']] = run.result()
    return run.events


def selection(graph, owners, clock):
    nodes = {k: n for k, n in graph['nodes'].items() if owners.get(k) == clock and k in owners}
    edges = {k: e for k, e in graph['edges'].items()
             if e['source'][5:] in nodes and e['target'][5:] in nodes}
    return {**graph, 'nodes': nodes, 'edges': edges}


def _inputs(graph):
    """Omit opaque native JSON (e.g. floating point data) outside the scalar VM."""
    def row(record):
        props = record.get('properties', {})
        _check(type(props) is dict and len(props) <= 256, 'invalid or oversized properties')
        fields = {}
        for key, value in props.items():
            try:
                fields[key] = _value(value)
            except ValueError:
                # A program actually reading this key must still fail, even for
                # negative queries. A null sentinel is never a valid operand.
                fields[key] = None
        return dict(record, properties=fields)

    return {**graph, **{table: {k: row(v) for k, v in graph[table].items()} for table in ('nodes', 'edges')}}


class Domain:
    """One host binding for one working turn. Never persist a session or a grant."""

    def __init__(self, rt, axis, channels=(), *, holder='scheduler'):
        self.axis = axis
        axes = tuple(sorted(set(rt['times']) | {axis}))
        self.ir, trust, self.instances = topology(axes, channels)
        self.instance = self.instances[axis]
        self.sid = self.instance['scope']
        self.authority = auth = Authority(self.ir, trust)
        rights = {auth.grant(holder, action, self.sid): holder for action in ('READ', 'TRANSFORM')}
        self.routes, mounts = {}, {}
        holders = {g['id']: g['holder'] for g in self.ir['meta_topology']['grants']}
        for i, (name, sender, target, receiver) in enumerate(channels):
            if sender != holder and target != axis:
                continue
            route = self.ir['meta_topology']['routes'][i]
            edge = route['source'], route['target'], route['valid_while']
            if edge not in mounts:
                mounts[edge] = auth.mount(i)
            self.routes[name] = i, sender, target, receiver
            for action, endpoint in [('PROJECT_OUT', route['out_grant']), ('INGEST', route['in_grant'])]:
                principal = holders[endpoint]
                rights[auth.grant(principal, action, route=i, mount=mounts[edge])] = principal
        self.holder = holder
        self.session = auth.bind(rights)

    def check(self, *, write=True):
        access = self.session()
        ref = self.sid, 1
        if ref not in access.read or (write and ref not in access.write):
            raise PermissionError('evolution scope access denied')

    def signal(self, name, bridge, *, receiving=False):
        """Only the channel code traverses a projection, never an actor or arbitrary payload."""
        self.check()
        if name not in self.routes:
            raise PermissionError('unbound bridge')
        i, sender, axis, receiver = self.routes[name]
        _check(bridge['from'] == sender and bridge['to'] == receiver and
               (axis == self.axis if receiving else sender == self.holder), 'wrong bridge endpoint')
        dest = self.instances[axis]
        pipe = self.session.pipeline()
        code = dest['slots']['code']
        ticket = pipe.project(i, [({code: i}, {})], arbitration='a0',
                              values={dest['metrics']['capacity']: 1}, held=[])
        window = pipe.deliver(ticket, target=dest['scope'])
        _check([r['fields'] for r in window['accepted']] == [{code: i}], 'bridge projection rejected')

    def settle(self, rt, graph, *, until=None, incoming=None, reference=False):
        self.check()
        axis, sid = self.axis, self.sid
        now = rt['times'][axis]
        counter_id = self.instance['metrics']['ticks']
        if not rt['programs'] and incoming is None and not reference and not any(
                axis in rt.get(key, {}) for key in _FACTS):
            # No graph subscription: one bare Counter command suffices. The
            # domain supports longer clocks than the exact graph arithmetic.
            _check(type(now) is int and type(until) is int and 0 <= now <= until, 'clock cannot move backwards')
            engine = self.session.runtime()
            with self.session.guard(()):
                engine.commit([dict(op='advance', scope=sid, metric=counter_id, delta=until)], expected_revision=0)
                self.check()
                rt['times'][axis] = engine.view(sid)['metrics'][counter_id]
            return []
        bp = self.ir['scope_blueprints'][self.instance['blueprint']]
        counter = next(m for m in bp['metrics'] if m['id'] == counter_id)
        projected = _inputs(selection(graph, rt['owners'], axis))
        slot = self.instance['slots']['local']
        data = dict(scope=dict(id=sid, gen=1), graph=projected, clock=axis)
        for key in _FACTS:
            if axis in rt.get(key, {}):
                data[key] = rt[key][axis]
        program = dict(op='evolution', selector=slot, clock=axis, counter=counter, programs=rt['programs'],
                       bindings=rt['bindings'], until=until, incoming=incoming, reference=reference)
        engine = Runtime(self.ir, self.session, initial={sid: dict(selections={slot: data})},
                         programs={sid: {'settle': program}})
        with self.session.guard(()):
            result = engine.commit([dict(op='advance', scope=sid, metric=counter_id, delta=now),
                                    dict(op='program', scope=sid, name='settle')], expected_revision=0)
            view = engine.view(sid)
            after = view['selections'][slot]
            self.check()
            for key in _FACTS:
                if after[key]:
                    rt.setdefault(key, {})[axis] = after[key]
                elif key in rt:
                    rt[key].pop(axis, None)
                    if not rt[key]:
                        del rt[key]
            for node, key, value in after['writes']:
                graph['nodes'][node]['properties'][key] = value
            rt['times'][axis] = view['metrics'][counter_id]
        return result['events'][0]['result']


@_api
def react(runtime, graph, clock, incoming):
    return Domain(runtime, clock).settle(runtime, graph, incoming=incoming)


@_api
def advance(runtime, graph, clock, until, *, reference=False):
    """Settle (times[clock], until] or through the first stable decision, atomically."""
    _qualified(clock)
    _bool(reference)
    _int(until)
    _int(runtime['times'][clock])
    _check(type(runtime['owners']) is dict and type(runtime['times']) is dict, 'missing clock scope')
    return Domain(runtime, clock).settle(runtime, graph, until=until, reference=reference)
