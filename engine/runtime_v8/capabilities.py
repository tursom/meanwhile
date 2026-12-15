"""Host-only scope authority for a single admitted v8 artifact.

    a = Authority(ir, trust)
    target = ir['meta_topology']['routes'][0]['target']
    a.mount(0)                         # or attach the actual condition edge
    out = a.grant('sender', 'PROJECT_OUT', route=0, delegable=True)
    inc = a.grant('receiver', 'INGEST', route=0)
    read = a.grant('receiver', 'READ', target)
    write = a.grant('receiver', 'TRANSFORM', target)
    session = a.bind({out: 'sender', inc: 'receiver', read: 'receiver', write: 'receiver'})
    runtime = session.runtime(initial=seeds)
    snapshot = a.export()              # timeline JSON, separate from Runtime content
    cid = canonical.digest(snapshot)    # pin in trusted timeline, NOT supplied by client
    restored = Authority.from_export(ir, trust, snapshot, expected_digest=cid,
                                     approvals=a.approvals)

Persist approvals.export() in the host's current authorization store; on restart
pass Approvals(current_approved_ids) and bind a new session. For delayed delivery:

    pipe = session.pipeline()
    ticket = pipe.project(0, [(fields, metrics)], arbitration='a0', values=values, held=0)
    window = pipe.deliver(ticket, target=target)

Use the same pipe for siblings and pass after=ticket for the next layer. Aliases
are transport-only; never write them to content roots or use them as local IDs.

Only the trusted host calls these APIs, including bind (authenticated callers),
project (fixed local snapshots), and lifecycle operations (after settling pending
work). Never accept a grant ID, snapshot, route index or holder as proof. A bare
Runtime(ir, session) supports Access checks, but use session.runtime() to serialize
publication with revocations and meter whole batches. New generations and dynamic
wires are available to pipelines, never substituted into a compiled Runtime.
"""

from contextlib import contextmanager
from copy import deepcopy
from functools import wraps
from secrets import token_hex
from threading import RLock

from compiler_v8 import canonical, verify

from . import projection
from .runtime import Access, Runtime


def _require(ok):
    if not ok:
        raise PermissionError('inaccessible')


def _name(value):
    _require(type(value) is str and 0 < len(value) <= 256)
    return value


def _locked(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return locked


def _narrow(base, limits):
    if limits is None:
        return base.copy()
    _require(type(limits) is dict and all(k in base and type(n) is int and 0 < n <= base[k]
                                         for k, n in limits.items()))
    return base | limits


def _minimum(left, right):
    return {key: min(n, right[key]) for key, n in left.items()}


class Approvals:
    """Live host ceiling shared by branches. Persist separately, never rewind."""

    def __init__(self, approved=()):
        self._lock = RLock()
        self._ids = {_name(key) for key in approved}

    @_locked
    def export(self):
        return sorted(self._ids)

    @_locked
    def revoke(self, key):
        self._ids.discard(key)


class Authority:
    def __init__(self, ir, trust, *, approvals=None):
        self._trust = deepcopy(trust)
        self._ir = verify(ir, self._trust)
        self.approvals = Approvals() if approvals is None else approvals
        self._lock = self.approvals._lock
        self._epoch = object()
        meta = self._ir['meta_topology']
        self._templates = meta['routes']
        self._roots = {g['id']: g for g in meta['grants']}
        self._state = dict(version=1, artifact=self._ir['artifact_digest'], tick=0,
                           scopes={}, edges={}, wires=[], grants={})
        for row in meta['scopes']:
            self._state['scopes'][row['id']] = dict(row, status='active')
        for i, route in enumerate(self._templates):
            self.wire(i, route['source'], route['target'])

    @_locked
    def export(self):
        data = dict(self._state, scopes=list(self._state['scopes'].values()))
        canonical.canonical_bytes(data)
        return deepcopy(data)

    @classmethod
    def from_export(cls, ir, trust, snapshot, *, expected_digest, approvals=None):
        """Restore from trusted CAS. No external approvals supplied => deny all old grants."""
        result = cls(ir, trust, approvals=approvals)
        result.rewind(snapshot, expected_digest=expected_digest)
        return result

    @_locked
    def rewind(self, snapshot, *, expected_digest):
        state = canonical.loads(snapshot if type(snapshot) in (str, bytes)
                                else canonical.canonical_bytes(snapshot))
        _require(canonical.digest(state) == expected_digest and type(state) is dict
                 and state.keys() == self._state.keys() and state['version'] == 1
                 and state['artifact'] == self._ir['artifact_digest'])
        state['scopes'] = {s['id']: s for s in state['scopes']}
        self._state = state
        self._epoch = object()

    @_locked
    def fork(self):
        data = self.export()
        return self.from_export(self._ir, self._trust, data, expected_digest=canonical.digest(data),
                                approvals=self.approvals)

    @_locked
    def advance(self, tick):
        _require(type(tick) is int and self._state['tick'] <= tick <= canonical.MAX_INT)
        self._state['tick'] = tick

    def _scope(self, sid):
        row = self._state['scopes'].get(_name(sid))
        _require(row and row['status'] != 'retired')
        return row

    def _ref(self, sid):
        return [sid, self._scope(sid)['gen']]

    def _current(self, ref):
        row = self._state['scopes'].get(ref[0])
        return row and row['gen'] == ref[1] and row['status'] != 'retired'

    @_locked
    def create(self, sid, blueprint):
        old = self._state['scopes'].get(_name(sid))
        _require((not old or old['status'] == 'retired') and blueprint in self._ir['scope_blueprints'])
        gen = old['gen'] + 1 if old else 1
        _require(gen <= canonical.MAX_INT)
        self._state['scopes'][sid] = dict(id=sid, gen=gen, blueprint=blueprint, status='active')
        return sid, gen

    @_locked
    def _transition(self, sid, before, after):
        row = self._scope(sid)
        _require(row['status'] in before)
        row['status'] = after

    def freeze(self, sid):
        self._transition(sid, ('active',), 'frozen')

    def resume(self, sid):
        self._transition(sid, ('frozen',), 'active')

    @_locked
    def archive(self, sid):
        row = self._scope(sid)
        before = row['status']
        self._transition(sid, ('active', 'frozen'), 'archived')
        row['previous'] = before

    @_locked
    def restore(self, sid):
        row = self._scope(sid)
        _require(row['status'] == 'archived')
        row['status'] = row.pop('previous')

    @_locked
    def retire(self, sid):
        ref = self._ref(sid)
        edges = self._state['edges']
        for key, edge in list(edges.items()):
            if ref in (edge['from_ref'], edge['to_ref']):
                del edges[key]
        self._scope(sid)['status'] = 'retired'

    def _edge(self, kind, child, parent, anchor):
        src, dst = self._ref(child), self._ref(parent)
        _require(src != dst)
        if anchor is not None:
            _require(kind != 'NestedIn' and type(anchor) in (list, tuple) and len(anchor) == 2 and _name(anchor[0])
                     and type(anchor[1]) is int and 0 < anchor[1] <= canonical.MAX_INT)
            anchor = list(anchor)
        return dict(kind=_name(kind), from_ref=src, to_ref=dst, anchor=anchor)

    @_locked
    def attach(self, kind, child, parent, *, anchor=None):
        """A new edge incarnation. An anchor is only (local ID, generation) in parent."""
        edges = self._state['edges']
        edge = self._edge(kind, child, parent, anchor)
        _require(all(self._scope(s)['status'] == 'active' for s in (child, parent)))
        if kind == 'NestedIn':
            parents = {e['from_ref'][0]: e['to_ref'][0] for e in edges.values() if e['kind'] == kind}
            _require(child not in parents)
            while parent in parents:
                parent = parents[parent]
                _require(parent != child)
        _require(edge not in edges.values())
        key = token_hex(16)
        edges[key] = edge
        return key

    @_locked
    def detach(self, edge):
        _require(self._state['edges'].pop(_name(edge), None) is not None)

    def _wire(self, index):
        wires = self._state['wires']
        _require(type(index) is int and 0 <= index < len(wires))
        wire = wires[index]
        _require(self._current(wire['source']) and self._current(wire['target']))
        return wire, self._templates[wire['template']]

    def _blueprint(self, sid):
        return self._ir['scope_blueprints'][self._scope(sid)['blueprint']]

    def _projection(self, wire, route):
        return next(p for p in self._blueprint(wire['source'][0])['projections']
                    if p['id'] == route['projection'])

    @_locked
    def wire(self, template, source, target, *, allow_cycle=False):
        """Instantiate a verified channel/policy on compatible local ports, without rights."""
        _require(type(template) is int and 0 <= template < len(self._templates)
                 and source != target and type(allow_cycle) is bool)
        route = self._templates[template]
        original = {s['id']: s['blueprint'] for s in self._ir['meta_topology']['scopes']}
        _require(self._scope(target)['blueprint'] == original[route['target']])
        src = self._blueprint(source)
        model = self._ir['scope_blueprints'][original[route['source']]]
        spec = next(p for p in model['projections'] if p['id'] == route['projection'])
        # A nested receiver can also be a source, but may not reinterpret a
        # projection's local field IDs, eligibility guard or metric bindings.
        if src != model:
            _require(spec in src['projections'] and spec['eligibility_ast'] is True)
            _require(all(s in src['slots'] for s in model['slots']
                         if s['id'] in spec['levels'][0]['fields']))
        wires = self._state['wires']
        wires.append(dict(template=template, source=self._ref(source), target=self._ref(target),
                          allow_cycle=allow_cycle))
        return len(wires) - 1

    @_locked
    def mount(self, route, *, anchor=None):
        wire, plan = self._wire(route)
        return self.attach(plan['valid_while'], wire['target'][0], wire['source'][0], anchor=anchor)

    def _condition(self, wire, plan, mount):
        matches = [key for key, e in self._state['edges'].items()
                   if (mount is None or key == mount) and e['kind'] == plan['valid_while']
                   and e['from_ref'] == wire['target'] and e['to_ref'] == wire['source']]
        _require(len(matches) == 1)
        return matches[0]

    @_locked
    def grant_attach(self, holder, kind, child, parent, *, anchor=None, delegable=False,
                     conditions=(), until=None):
        """Authorize only this relation and its exact generation-pinned endpoints."""
        edge = self._edge(kind, child, parent, anchor)
        base = dict(action='ATTACH', ref=edge['from_ref'], relation=edge, route=None,
                    mount=None, fields=[], limits={}, until=canonical.MAX_INT)
        return self._issue(base, None, holder, delegable, conditions, None, None, until)

    @_locked
    def grant(self, holder, action, scope=None, *, route=None, mount=None, delegable=False,
              conditions=(), fields=None, limits=None, until=None):
        """Issue one right. Route roots are pinned to the artifact holder and revision."""
        if route is None:
            _require(action in ('READ', 'TRANSFORM', 'META_READ') and mount is None)
            ref, allowed, bounds = self._ref(scope), [], {}
        else:
            _require(scope is None and action in ('PROJECT_OUT', 'INGEST'))
            wire, plan = self._wire(route)
            outbound = action == 'PROJECT_OUT'
            root = self._roots[plan['out_grant' if outbound else 'in_grant']]
            _require(root['holder'] == holder)
            ref = wire['source' if outbound else 'target']
            mount = self._condition(wire, plan, mount)
            allowed = self._projection(wire, plan)['levels'][0]['fields']
            bounds = plan['limits']
        base = dict(action=action, ref=ref, route=route, mount=mount, fields=allowed,
                    limits=bounds, until=canonical.MAX_INT)
        return self._issue(base, None, holder, delegable, conditions, fields, limits, until)

    def _issue(self, base, parent, holder, delegable, conditions, fields, limits, until):
        _require(type(delegable) is bool)
        conditions = list(conditions)
        _require(all(_name(c) in self._state['edges'] for c in conditions))
        until = base['until'] if until is None else until
        _require(type(until) is int and self._state['tick'] < until <= base['until'])
        fields = base['fields'] if fields is None else sorted(set(fields))
        _require(set(fields) <= set(base['fields']))
        cap = dict(base, holder=_name(holder), parent=parent, delegable=delegable, conditions=conditions,
                   fields=fields, until=until, limits=_narrow(base['limits'], limits))
        key = token_hex(24)  # immutable issuance, not an external credential
        self._state['grants'][key] = cap
        self.approvals._ids.add(key)
        return key

    @_locked
    def delegate(self, parent, holder, *, by, delegable=False, conditions=(), fields=None,
                 limits=None, until=None):
        base = self._live(parent)
        _require(base and base['holder'] == by and base['delegable'])
        return self._issue(base, parent, holder, delegable, conditions, fields, limits, until)

    @_locked
    def revoke(self, key):
        _require(key in self._state['grants'])
        self._state['grants'][key]['revoked'] = True
        self.approvals.revoke(key)

    def _live(self, key):
        state = self._state
        leaf = state['grants'].get(key)
        while key is not None:
            cap = state['grants'].get(key)
            if (not cap or cap.get('revoked') or key not in self.approvals._ids or state['tick'] >= cap['until']
                    or not self._current(cap['ref'])
                    or (cap['action'] == 'ATTACH' and not self._current(cap['relation']['to_ref']))
                    or (cap['mount'] is not None and cap['mount'] not in state['edges'])
                    or any(c not in state['edges'] for c in cap['conditions'])):
                return None
            key = cap['parent']
        return leaf

    @_locked
    def bind(self, callers):
        """Pin exactly these issuances to independently authenticated host principals."""
        caps = {}
        for key, holder in callers.items():
            cap = self._live(key)
            _require(cap and cap['holder'] == _name(holder))
            slot = (cap['action'], cap['route'] if cap['route'] is not None else cap['ref'][0])
            _require(slot not in caps)
            caps[slot] = key
        return Session(self, caps)


class BudgetExceeded(ValueError):
    """No partial projection may be published."""


class _Budget:
    def __init__(self):
        self.ceiling = None
        self.used = dict(max_depth=0, max_nodes=0, max_bytes=0)

    def charge(self, limits, nodes, size):
        ceiling = limits if self.ceiling is None else _minimum(self.ceiling, limits)
        cost = dict(max_depth=1, max_nodes=nodes, max_bytes=size)
        total = {k: n + self.used[k] for k, n in cost.items()}
        if any(n > ceiling[k] for k, n in total.items()):
            raise BudgetExceeded('projection budget exceeded')
        self.ceiling, self.used = ceiling, total


class Session:
    """Branch-local Access provider. Only Authority.bind authenticates the holders."""

    def __init__(self, authority, caps):
        self._auth = authority
        self._lock = authority._lock
        self._epoch = authority._epoch
        self._caps = caps

    def _cap(self, action, slot):
        _require(self._epoch is self._auth._epoch)
        return self._auth._live(self._caps.get((action, slot)))

    @_locked
    def meta(self, sid):
        _require(self._cap('META_READ', _name(sid)))
        return self._auth._scope(sid).copy()

    @_locked
    def attach(self, child):
        cap = self._cap('ATTACH', _name(child))
        _require(cap)
        edge = cap['relation']
        return self._auth.attach(edge['kind'], child, edge['to_ref'][0], anchor=edge['anchor'])

    @_locked
    def detach(self, child, key):
        cap = self._cap('ATTACH', _name(child))
        _require(cap and self._auth._state['edges'].get(_name(key)) == cap['relation'])
        self._auth.detach(key)

    def _route(self, index, *, allow_frozen=False):
        auth = self._auth
        wire, plan = auth._wire(index)
        out, inc = self._cap('PROJECT_OUT', index), self._cap('INGEST', index)
        _require(out and inc and out['mount'] == inc['mount'])
        for cap in (out, inc):
            status = auth._scope(cap['ref'][0])['status']
            _require(status == 'active' or (allow_frozen and status == 'frozen'))
        spec = auth._projection(wire, plan)
        fields = set(out['fields']) & set(inc['fields'])
        levels = [level for level in spec['levels'] if fields.issuperset(level['fields'])]
        _require(levels)
        bounds = spec['limits']
        limits = _minimum(_minimum(out['limits'], inc['limits']),
                          dict(max_depth=bounds['max_hops'], max_nodes=bounds['max_visited_nodes'],
                               max_bytes=bounds['max_bytes']))
        return wire, plan, dict(spec, levels=levels), limits

    def _static(self, index):
        """Runtime has one source row and no per-grant LoD override. Reserve its upper bound."""
        auth = self._auth
        _require(type(index) is int and 0 <= index < len(auth._templates))
        wire, plan, spec, limits = self._route(index)
        _require(spec == auth._projection(wire, plan))
        top = spec['levels'][0]['fields']
        slots = auth._blueprint(plan['source'])['slots']
        largest = {}
        for slot in slots:
            if slot['id'] in top:
                largest[slot['id']] = (False if slot['kind'] == 'Boolean' else
                                       max((slot['min'], slot['max']), key=lambda n: len(str(n))))
        return wire, limits, len(canonical.canonical_bytes(largest))

    @_locked
    def __call__(self):
        auth = self._auth
        _require(self._epoch is auth._epoch)
        read, write, routes = set(), set(), set()
        for action, sid in self._caps:
            if action not in ('READ', 'TRANSFORM'):
                continue
            cap = self._cap(action, sid)
            if cap:
                status = auth._scope(sid)['status']
                if action == 'READ' and status in ('active', 'frozen'):
                    read.add(tuple(cap['ref']))
                if action == 'TRANSFORM' and status == 'active':
                    write.add(tuple(cap['ref']))
        for i, plan in enumerate(auth._templates):
            try:
                _, limits, size = self._static(i)
            except PermissionError:
                continue
            if size <= limits['max_bytes']:
                routes.add((plan['out_grant'], plan['in_grant']))
        return Access(deepcopy(auth._trust), frozenset(read), frozenset(write), frozenset(routes))

    @contextmanager
    def guard(self, commands):
        """For host adapters: keep the lock through publication, never through worker waits."""
        with self._lock:
            _require(self._epoch is self._auth._epoch)
            budget, paths = _Budget(), {}
            for op in commands:
                if type(op) is not dict or op.get('op') != 'window':
                    continue
                for index in op.get('routes', ()):
                    wire, limits, size = self._static(index)
                    source, target = tuple(wire['source']), tuple(wire['target'])
                    ancestors = paths.get(source, set()) | {source}
                    _require(target not in ancestors)
                    paths.setdefault(target, set()).update(ancestors)
                    budget.charge(limits, 1, size)
            yield

    def runtime(self, *, initial=None):
        return _GuardedRuntime(self._auth._ir, self, initial=initial)

    def pipeline(self):
        return Pipeline(self)


class _GuardedRuntime(Runtime):
    def _run(self, commands, expected, **kwargs):
        commands = canonical.loads(canonical.canonical_bytes(commands))
        with self._authority.guard(commands):
            return super()._run(commands, expected, **kwargs)

    def view(self, scope):
        with self._authority.guard(()):
            return super().view(scope)


class Pipeline:
    """One host request tree. Each hop reprojects a fresh LOCAL source snapshot.

    project returns a private one-shot ticket. deliver returns a local window,
    not a reference to any candidate. A delivered ticket can identify the parent
    hop for parallel children, never the object that produced a sample.
    """

    def __init__(self, session):
        self._session = session
        self._lock = session._lock
        self._budget = _Budget()
        self._pending = {}
        self._paths = {}

    def _path(self, path, *, allow_frozen=False):
        previous = None
        seen = set()
        for index in path:
            wire, _, spec, limits = self._session._route(index, allow_frozen=allow_frozen)
            source, target = tuple(wire['source']), tuple(wire['target'])
            _require(previous is None or source == previous)
            seen.add(source)
            _require(wire['allow_cycle'] or target not in seen)
            previous = target
        return wire, spec, limits

    @_locked
    def project(self, route, snapshots, *, arbitration, values, held, after=None):
        """snapshots: trusted (local scalar fields, local metrics) pairs; no raw delivery API."""
        _require(after is None or type(after) is object and after in self._paths)
        path = self._paths.get(after, ()) + (route,)
        wire, spec, limits = self._path(path)
        bp = self._session._auth._blueprint(wire['target'][0])
        # Filter before allocating visible bandwidth. Neither hidden metadata
        # nor a source ordering key enters the competition or ticket store.
        visible = dict(spec, eligibility_ast=True)
        names = spec['levels'][0]['fields']
        candidates, size = [], 0
        try:
            for i, (fields, metrics) in enumerate(snapshots):
                if i >= canonical.MAX_NODES:
                    raise BudgetExceeded('projection budget exceeded')
                eligible = projection._evaluate(spec['eligibility_ast'], fields, metrics)
                if type(eligible) is not bool:
                    raise ValueError('invalid guard')
                if not eligible:
                    continue
                frame = {k: fields[k] for k in names}
                size += len(canonical.canonical_bytes(frame))
                candidates.append((visible, frame, {}))
                if len(candidates) > limits['max_nodes'] or size > limits['max_bytes']:
                    raise BudgetExceeded('projection budget exceeded')
            result = projection.window(bp, arbitration, values, held, candidates)
        except BudgetExceeded:
            raise
        except (KeyError, ValueError, TypeError, IndexError):
            raise ValueError('invalid projection') from None
        self._budget.charge(limits, len(candidates), size)
        ticket = object()
        self._pending[ticket] = path, result
        return ticket

    @_locked
    def deliver(self, ticket, *, target):
        """A frozen path stays queued; a failed authorization consumes the ticket."""
        _require(type(ticket) is object and ticket in self._pending)
        path, result = self._pending[ticket]
        try:
            wire, _, _ = self._path(path, allow_frozen=True)
            _require(wire['target'][0] == _name(target))
        except PermissionError:
            del self._pending[ticket]
            raise
        self._path(path)
        del self._pending[ticket]
        for row in result.get('accepted', result.get('samples', [])):
            row['alias'] = token_hex(16)
        if result.get('focus'):
            result['focus']['alias'] = token_hex(16)
        self._paths[ticket] = path
        return result
