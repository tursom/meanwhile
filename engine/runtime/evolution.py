"""Clock-local graph effects on a private selection. No native graph or ledger access."""

import json

from compiler.evolution import LIMIT, Plan, _api, _bool, _check, _int, _qualified, _value
from compiler.evolution_scopes import topology
from . import metrics
from .capabilities import Authority
from .runtime import Runtime

MAX_WORK, MAX_WRITES, MAX_EVENTS = 1_000_000, 100_000, 8192
MAX_DELTA, MAX_FANOUT = 64, 1024


def _generation(node):
    gen = node.get('generation', 0)
    _check(type(gen) is str and 0 < len(gen) <= 128 or _int(gen) >= 0, 'invalid generation')
    return gen


class _Graph:
    """Validate the projection and restrict it to active generations before execution."""

    def __init__(self, graph):
        _check(graph.get('complete', True) is True and graph.get('authorized', True) is True,
               'incomplete or unauthorized graph')
        nodes, edges = graph['nodes'], graph['edges']
        _check(type(nodes) is dict and type(edges) is dict and len(nodes) <= 4096 and len(edges) <= 16384,
               'graph budget exceeded')
        self.graph = graph
        self.nodes, self.edges = {}, {}
        for key, node in sorted(nodes.items()):
            if not _bool(node.get('enabled', True)):
                continue
            _check(type(key) is str and 0 < len(key) <= 128 and ':' not in key, 'invalid node id')
            _check(node.get('authorized', True) is True, 'unauthorized node')
            props = node.get('properties', {})
            _check(type(props) is dict and len(props) <= 256, 'invalid or oversized node properties')
            self.nodes[key] = dict(type=_qualified(node['type']), generation=_generation(node), properties=props)
        for key, edge in sorted(edges.items()):
            src, dst = edge['source'], edge['target']
            if not (src.startswith('node:') and dst.startswith('node:')):
                continue
            src, dst = src[5:], dst[5:]
            if src not in self.nodes or dst not in self.nodes:
                continue
            if not _bool(edge.get('enabled', True)):
                continue
            if any(edge.get(end+'_generation', self.nodes[n]['generation']) != self.nodes[n]['generation']
                   for end, n in [('source', src), ('target', dst)]):
                continue
            _check(edge.get('authorized', True) is True, 'unauthorized edge')
            self.edges[key] = dict(source=src, target=dst, type=_qualified(edge['type']),
                                   properties=edge.get('properties', {}))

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


def _expr(value):
    # Lowered instructions are tuples; a list is always a set literal, even
    # when its contents happen to spell an instruction such as ['read','x','n'].
    if type(value) is list:
        return {'literal': value}
    if type(value) is tuple:
        return tuple(map(_expr, value))
    return value


def _rule(rule):
    return dict(vars(rule), guard=_expr(rule.guard), watch=_expr(rule.watch),
                locals={k: _expr(v) for k, v in rule.locals.items()},
                outputs={k: _expr(v) for k, v in rule.outputs.items()},
                changes=[dict(vars(c), value=_expr(c.value)) for c in rule.changes])


def _run(op, programs, bindings, graph, **state):
    from meanwhile_native import evolution
    scope = _Graph(graph)
    plan = Plan(programs, bindings, scope)
    providers = {r.id: r for r in plan.providers.values()}
    projection = dict(nodes=scope.nodes, edges=scope.edges)
    if op == 'derive':  # Settlement projections have already passed through _inputs.
        projection = _inputs(projection)
    request = dict(op=op, rules=[_rule(r) for r in (*plan.rules, *providers.values())],
                   order=plan.order, node_types=graph.get('node_types', {}), **projection, **state,
                   limits=dict(work=MAX_WORK, writes=MAX_WRITES, events=MAX_EVENTS,
                               delta=MAX_DELTA, fanout=MAX_FANOUT))
    return json.loads(evolution(json.dumps(request, separators=(',', ':'), allow_nan=False)))


@_api
def validate(programs, bindings, graph):
    """Check declarations, binding dependencies and the supplied initial projection."""
    derive(programs, bindings, graph)


@_api
def derive(programs, bindings, graph):
    """Evaluate active slots on an already authorized, complete graph without writing it."""
    return _run('derive', programs, bindings, graph)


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
    run = _run('settle', program['programs'], program['bindings'], data['graph'],
               clock=clock, now=start, until=program['until'], incoming=program['incoming'],
               reference=program['reference'], program_pending=data.get('program_pending', []),
               program_remainders=data.get('program_remainders', {}), program_watches=data.get('program_watches', {}))
    # This host blueprint has one independent Counter with no subscriptions.
    # Only the settled prefix is advanced, never the unobserved requested tail.
    metrics.advance(dict(metrics=[counter], rules=[]), local['metrics'], local['fields'],
                    counter['id'], run['now'] - start)
    local['selections'][program['selector']] = run['result']
    return run['events']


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
