"""A trusted host binds one runtime to one verified plan and a live authority.

The public API accepts local slot identifiers, never source symbols or raw frames.
There are no model calls, filesystem access, save mutations or implicit dispatch.
"""

from copy import copy, deepcopy
from dataclasses import dataclass
from threading import Lock
from typing import Callable

from compiler import canonical, verify
from compiler.expressions import evaluate
from compiler.verifier import TrustContext

from . import metrics, projection, transforms
from .programs import bind_contributions
from .reducers import ContributionBatch, contribution_key


@dataclass(frozen=True)
class Access:
    """Host-only snapshot. Route pairs must be live for both holders and condition."""
    trust: TrustContext
    read: frozenset[tuple[str, int]] = frozenset()
    write: frozenset[tuple[str, int]] = frozenset()
    routes: frozenset[tuple[str, str]] = frozenset()


class Conflict(ValueError):
    """The expected revision is stale."""


class SemanticRequired(ValueError):
    """An explicit semantic dependency stopped execution before publication."""

    def __init__(self, task):
        self.task = task
        super().__init__('semantic judgment required')


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _record(rows, name):
    for row in rows:
        if row['id'] == name:
            return row
    raise ValueError('unknown local identifier')


def _copy_json(data):
    return canonical.loads(canonical.canonical_bytes(data))


def _trust_bytes(trust):
    # Retain a value snapshot, not references to the host's mutable approval tables.
    return canonical.canonical_bytes(dict(lockfile=dict(trust.lockfile), scopes=trust.scopes,
        grants=dict(trust.grants), limits=dict(trust.limits),
        contracts={k: dict(v) for k, v in trust.contracts.items()}))


def _assign(bp, fields, updates):
    _check(type(updates) is dict, 'expected field map')
    for name, value in updates.items():
        slot = _record(bp['slots'], name)
        valid = ((slot['kind'] == 'Integer' and type(value) is int and slot['min'] <= value <= slot['max'])
                 or (slot['kind'] == 'Boolean' and type(value) is bool)
                 or (slot['kind'] == 'Text' and type(value) is str and 1 <= len(value) <= 4096)
                 or (slot['kind'] == 'FrameText' and canonical.frame_text_fits(value, slot['max_utf8_bytes'])))
        _check(valid, 'invalid local scalar assignment')
        fields[name] = value


def _initial(bp, seed):
    _check(type(seed) is dict and seed.keys() <= {'fields', 'selections', 'holdings'}, 'invalid scope seed')
    fields = {item['id']: item['value'] for item in bp['initial']}
    _assign(bp, fields, seed.get('fields', {}))
    selections = seed.get('selections', {})
    _check(type(selections) is dict, 'expected local selections')
    for key, selection in selections.items():
        slot = _record(bp['slots'], key)
        _check(slot['kind'] == 'Selector' and type(selection) is dict, 'invalid selection')
    holdings = seed.get('holdings', {})
    _check(type(holdings) is dict, 'expected holdings map')
    for key, held in holdings.items():
        arb = _record(bp['arbitrations'], key)
        cap = _record(bp['metrics'], arb['capacity_metric'])['initial']
        if arb['mode'] == 'single_focus_preempt':
            _check(type(held) is int and 0 <= held <= cap, 'invalid focus')
        else:
            _check(arb['mode'] == 'multi_slot_preempt' and held == [], 'unsupported initial holdings')
    state = metrics.initialize(bp)
    metrics.values(bp, state, fields)
    return dict(fields=fields, selections=selections, holdings=holdings, metrics=state, windows={})


_COMMANDS = {
    'assign': {'fields'}, 'advance': {'metric', 'delta'}, 'gauge': {'metric', 'value'},
    'invoke': {'rule'}, 'window': {'arbitration', 'routes'}, 'share': {'arbitration', 'weights'},
    'program': {'name'},
}


class Runtime:
    """One in-memory branch. Never hand the runtime or its trust provider to a model."""

    def __init__(self, ir, authority: Callable[[], Access], *, initial=None, programs=None):
        self._authority = authority
        trust = authority().trust
        self._ir = verify(ir, trust)
        self._verified_trust = _trust_bytes(trust)
        meta = self._ir['meta_topology']
        self._refs = {s['id']: (s['id'], s['gen']) for s in meta['scopes']}
        self._plans = {s['id']: self._ir['scope_blueprints'][s['blueprint']] for s in meta['scopes']}
        self._bound_fields = {sid: {e['bind'] for rule in bp['rules'] for e in rule['effects'] if 'bind' in e}
                              for sid, bp in self._plans.items()}
        self._routes = meta['routes']
        self._programs = _copy_json(programs or {})
        _check(type(self._programs) is dict and self._programs.keys() <= self._refs.keys(),
               'invalid graph program bindings')
        self._protected = {sid: policies for sid, table in self._programs.items()
                           if (policies := bind_contributions(self._plans[sid], table))}
        seeds = {} if initial is None else _copy_json(initial)
        _check(type(seeds) is dict and seeds.keys() <= self._refs.keys(), 'invalid initial scope')
        self._state = {s: _initial(bp, seeds.get(s, {})) for s, bp in self._plans.items()}
        for sid, policies in self._protected.items():
            self._state[sid]['contributions'] = {rid: {} for rid in policies}
        self._revision = 0
        self._lock = Lock()

    def _at_snapshot(self, snapshot):
        """Reuse the verified program tables, never a working frame or a grant."""
        self._authorize(())
        engine = copy(self)
        engine._lock = Lock()
        engine._state = snapshot['state']
        engine._revision = snapshot['revision']
        return engine

    @property
    def revision(self):
        with self._lock:
            return self._revision

    def _authorize(self, scopes, routes=(), *, write=False):
        access = self._authority()
        if _trust_bytes(access.trust) != self._verified_trust:
            verify(self._ir, access.trust)
        for scope in scopes:
            ref = self._refs.get(scope)
            if not ref or ref not in access.read or (write and ref not in access.write):
                raise PermissionError('scope access denied')
        for i in routes:
            _check(type(i) is int and 0 <= i < len(self._routes), 'invalid route')
            route = self._routes[i]
            if (route['out_grant'], route['in_grant']) not in access.routes:
                raise PermissionError('route not active for this caller')
        return access.trust.limits

    def view(self, scope):
        """Authorized local state at a single revision. No implicit rule execution."""
        _check(type(scope) is str, 'invalid scope')
        self._authorize([scope])
        with self._lock:
            state = self._state[scope]
            revision = self._revision
        view = deepcopy(state)
        view.pop('ledgers', None)
        view.pop('contributions', None)
        view.pop('domain_private', None)
        view['metrics'] = metrics.values(self._plans[scope], state['metrics'], state['fields'])
        return dict(revision=revision, scope=scope, gen=self._refs[scope][1], **view)

    def _program(self, scope, name):
        table = self._programs.get(scope, {})
        if type(name) is not str or name not in table:
            raise PermissionError('program not bound for this scope')
        return table[name]

    def recall(self, scope, name, seeds):
        from .programs import recall
        self._authorize([scope])
        with self._lock:
            state = self._state[scope]
        ref = dict(id=scope, gen=self._refs[scope][1])
        return recall(state, ref, self._program(scope, name), _copy_json(seeds))

    def preview(self, commands):
        return self._run(commands, None)

    def commit(self, commands, *, expected_revision):
        _check(type(expected_revision) is int and expected_revision >= 0, 'expected revision required')
        return self._run(commands, expected_revision)

    def _run(self, commands, expected, *, on_task=None, before_command=None, before_bind=None,
             before_batch=None, after_batch=None):
        commands = _copy_json(commands)
        _check(type(commands) is list and 0 < len(commands) <= 256, 'invalid batch size')
        scopes, routes = set(), set()
        for op in commands:
            _check(type(op) is dict and type(op.get('scope')) is str and type(op.get('op')) is str
                   and op['op'] in _COMMANDS, 'invalid command')
            args = op.keys() - {'scope', 'op'}
            if op['op'] == 'window':
                args.discard('receipt')  # Required or forbidden by the receiving projection.
                args.discard('receipts')
            _check(args == _COMMANDS[op['op']], 'invalid command')
            scopes.add(op['scope'])
            if op['op'] == 'window':
                ids = op['routes']
                _check(type(ids) is list and ids and all(type(i) is int for i in ids)
                       and len(set(ids)) == len(ids), 'invalid route selection')
                routes.update(ids)
        limits = self._authorize(scopes, routes, write=True)
        with self._lock:
            base = self._revision
            if expected is not None and base != expected:
                raise Conflict('stale revision')
            working = self._state.copy()
        if before_batch is not None:
            # PersistentRuntime owns a private snapshot. Settle earlier barriers
            # after command authorization and before copying the working scopes.
            before_batch(commands)
        for scope in scopes:
            working[scope] = deepcopy(working[scope])
        batch = _Batch(self, working, limits, on_task=on_task, before_bind=before_bind)
        pending = None
        try:
            for command in commands:
                if before_command is not None:
                    before_command(command)
                batch.execute(command)
            batch.finish()
            if after_batch is not None:
                after_batch()
        except SemanticRequired as exc:
            pending = exc.task
        for scope in scopes:
            canonical.canonical_bytes(working[scope])
        events = _copy_json(batch.events)
        self._authorize(scopes, routes, write=True)
        if expected is not None:
            with self._lock:
                if self._revision != base:
                    raise Conflict('revision changed during evaluation')
                if pending is not None:
                    raise SemanticRequired(pending)
                self._state = working
                self._revision += 1
        return dict(revision=base + int(expected is not None), published=expected is not None,
                    pending=pending, events=events)


class _Batch:
    def __init__(self, runtime, state, limits, *, on_task=None, before_bind=None):
        self.runtime = runtime
        self.state = state
        self.events = []
        self.on_task = on_task
        self.before_bind = before_bind
        self.active_routes = ()
        self.contributions = {}
        self.remaining = min(65536, limits.get('max_cascade_steps', 4096))

    def spend(self, n=1):
        self.remaining -= n
        _check(self.remaining >= 0, 'batch budget exceeded')

    def execute(self, op):
        self.spend()
        self.active_routes = tuple(op.get('routes', ()))
        sid, kind = op['scope'], op['op']
        bp, local = self.runtime._plans[sid], self.state[sid]
        state, fields = local['metrics'], local['fields']
        if kind in ('advance', 'gauge'):
            if kind == 'advance':
                events = metrics.advance(bp, state, fields, op['metric'], op['delta'], budget=self.remaining)
            else:
                events = metrics.set_gauge(bp, state, fields, op['metric'], op['value'], budget=self.remaining)
            for event in events:
                self.fire(sid, event['trigger'], event['values'], at=event['at'])
        elif kind == 'assign':
            _check(type(op['fields']) is dict and self.runtime._bound_fields[sid].isdisjoint(op['fields']),
                   'invalid assignment or frame-owned field')
            self.assign(sid, op['fields'], metrics.values(bp, state, fields))
        elif kind == 'invoke':
            rule = _record(bp['rules'], op['rule'])
            _check(rule['trigger']['kind'] == 'explicit', 'only explicit rules can be invoked')
            self.fire(sid, rule['trigger'], metrics.values(bp, state, fields), only=rule['id'])
        elif kind == 'program':
            from .programs import execute
            name = op['name']
            ref = dict(id=sid, gen=self.runtime._refs[sid][1])
            result = execute(local, ref, name, self.runtime._program(sid, name))
            self.events.append(dict(scope=sid, program=name, result=result))
        else:
            self.sample(sid, op)

    def assign(self, sid, updates, before):
        bp, local = self.runtime._plans[sid], self.state[sid]
        _assign(bp, local['fields'], updates)
        after = metrics.values(bp, local['metrics'], local['fields'])
        self.transitions(sid, before, after)
        return after

    def transitions(self, sid, before, after):
        for metric in self.runtime._plans[sid]['metrics']:
            key = metric['id']
            if metric['kind'] != 'Derived' or not metric['states'] or key not in before:
                continue
            def position(value):
                for i, (lo, hi, _) in enumerate(metric['states']):
                    if lo <= value <= hi:
                        return i
                raise ValueError('unmapped metric state')
            start, end = position(before[key]), position(after[key])
            step = 1 if start < end else -1
            for i in range(start, end, step):
                trigger = {'kind': 'transition', 'metric': key, 'from': metric['states'][i][2],
                           'to': metric['states'][i + step][2]}
                self.fire(sid, trigger, after)

    def sample(self, sid, op):
        bp, local = self.runtime._plans[sid], self.state[sid]
        key = op['arbitration']
        arb = _record(bp['arbitrations'], key)
        values = metrics.values(bp, local['metrics'], local['fields'])
        if op['op'] == 'share':
            _check(arb['mode'] == 'proportional_share', 'expected proportional arbitration')
            weights = op['weights']
            _check(type(weights) is list and 0 < len(weights) <= 256, 'invalid weight count')
            self.spend(len(weights))
            result = dict(shares=projection.share(values[arb['capacity_metric']], weights))
        else:
            _check(arb['mode'] in ('single_focus_preempt', 'multi_slot_preempt'), 'expected window arbitration')
            self.spend(len(op['routes']))
            candidates, targets = [], set()
            for i in op['routes']:
                route = self.runtime._routes[i]
                _check(route['target'] == sid, 'route not bound to this scope')
                inlet = _record(bp['slots'], route['inlet'])
                _check('projection' in inlet, 'unbound inlet projection')
                targets.add(inlet['projection'])
                source = route['source']
                source_bp, data = self.runtime._plans[source], self.state[source]
                spec = deepcopy(_record(source_bp['projections'], route['projection']))
                for bound in ('max_bytes', 'max_nodes'):
                    dest = 'max_visited_nodes' if bound == 'max_nodes' else bound
                    spec['limits'][dest] = min(spec['limits'][dest], route['limits'][bound])
                # Only source-local values may participate in the eligibility guard.
                src_values = metrics.values(source_bp, data['metrics'], data['fields'])
                candidates.append((spec, data['fields'], src_values))
            _check(len(targets) == 1, 'mixed receiving projections in one window')
            trigger = dict(kind='frame', projection=targets.pop())
            ingress, tokens = self.ingress(sid, trigger, op)
            held = local['holdings'].get(key, 0 if arb['mode'] == 'single_focus_preempt' else [])
            result = projection.window(bp, key, values, held, candidates, ingress=ingress)
            local['holdings'][key] = result['held']
            accepted = result.get('accepted', result.get('samples', []))
            if result.get('focus'):
                accepted = [result['focus'], *accepted]
            decisions = {}
            for item in accepted:
                receipt = tokens[item.pop('group')] if ingress is not None else None
                fired = set() if ingress is not None and len(accepted) > 1 else None
                values = self.fire(sid, trigger, values, frame=item['fields'], receipt=receipt, fired=fired)
                if fired is not None:
                    # Even when all tied readings fit, a stateful guard must not
                    # choose a receipt by the order of indistinguishable paths.
                    key_bytes = canonical.canonical_bytes(item)
                    _check(decisions.setdefault(key_bytes, fired) == fired, 'ambiguous contribution order')
        local['windows'][key] = result
        self.events.append(dict(scope=sid, arbitration=key, result=result))

    def identity(self, sid, policy, receipt):
        ref = dict(id=sid, gen=self.runtime._refs[sid][1])
        return dict(scope=ref, target=ref, slot=policy['slot'], source=dict(receipt=receipt), event='frame',
                    rule=dict(id=policy['rule'], version=policy['version']), site=policy['site'])

    def ingress(self, sid, trigger, op):
        policies = self.runtime._protected.get(sid, {})
        rules = [r['id'] for r in self.runtime._plans[sid]['rules'] if r['trigger'] == trigger]
        if policies.keys().isdisjoint(rules):
            _check('receipt' not in op and 'receipts' not in op, 'unexpected window receipt')
            return None, ()
        if 'receipt' in op:
            _check('receipts' not in op and len(op['routes']) == 1, 'receipt requires one route')
            receipts = [op['receipt']]
        else:
            receipts = op.get('receipts')
        _check(type(receipts) is list and len(receipts) == len(op['routes'])
               and all(type(t) is str and t.strip() for t in receipts), 'expected one local receipt per route')
        indices = {}
        groups = [indices.setdefault(token, len(indices)) for token in receipts]
        prior = []
        for token in indices:
            # A replay can bypass competition only if every consumer is finished.
            payload = {}
            for rid in rules:
                if rid not in policies:
                    break
                batch = self.contributions.get((sid, rid))
                ledger = batch.state if batch else self.state[sid]['contributions'][rid]
                key = contribution_key(self.identity(sid, policies[rid], token))
                if key not in ledger:
                    break
                payload.update(ledger[key])
            else:
                prior.append(payload)
                continue
            prior.append(None)
        return dict(groups=groups, prior=prior), list(indices)

    def admit(self, sid, rule, policy, frame, receipt):
        # A missing optional field disables the whole protected tuple, including binds.
        for effect in rule['effects']:
            fields = [effect['from_field']] if 'bind' in effect else effect.get('fields', ())
            for key in fields:
                if key not in frame:
                    _check(_record(self.runtime._plans[sid]['slots'], key)['kind'] == 'FrameText',
                           'missing frame field')
                    return False
        rid = rule['id']
        if (sid, rid) not in self.contributions:
            ledger = self.state[sid]['contributions'][rid]
            self.contributions[sid, rid] = ContributionBatch(ledger, max_records=policy['max_records'],
                                                             max_bytes=policy['max_bytes'])
        return self.contributions[sid, rid].offer(self.identity(sid, policy, receipt), frame)

    def finish(self):
        for (sid, rid), batch in self.contributions.items():
            self.state[sid]['contributions'][rid] = batch.finish()

    def fire(self, sid, trigger, values, *, frame=None, receipt=None, fired=None, only=None, at=None):
        bp, local = self.runtime._plans[sid], self.state[sid]
        updates = {}
        for rule in bp['rules']:
            if rule['trigger'] != trigger or (only is not None and rule['id'] != only):
                continue
            self.spend()
            inputs = local['fields'] if frame is None else frame
            if evaluate(rule['guard_ast'], inputs | values) is not True:
                continue
            policy = self.runtime._protected.get(sid, {}).get(rule['id'])
            if policy and not self.admit(sid, rule, policy, frame, receipt):
                continue
            if fired is not None:
                fired.add(rule['id'])
            for effect in rule['effects']:
                self.spend()
                if 'bind' in effect:
                    source = effect['from_field']
                    _check(frame is not None, 'missing frame')
                    if source not in frame:
                        _check(_record(bp['slots'], source)['kind'] == 'FrameText', 'missing frame field')
                        continue
                    updates[effect['bind']] = frame[source]
                    continue
                if 'append_to' in effect:
                    self.spend(len(effect['fields']))
                    _check(frame is not None, 'missing frame')
                    missing = [k for k in effect['fields'] if k not in frame]
                    if missing:
                        _check(all(_record(bp['slots'], k)['kind'] == 'FrameText' for k in missing),
                               'missing frame field')
                        continue  # Never write a partial record or reuse an older utterance.
                    key = effect['append_to']
                    entries = local.setdefault('journals', {}).setdefault(key, [])
                    _check(len(entries) < effect['max_entries'], 'frame journal full')
                    # A journal-local occurrence, never a digest of the source or other recipients.
                    entries.append(dict(logical_event=f'frame:{len(entries)}', at=at,
                                        result={k: frame[k] for k in effect['fields']}))
                    self.events.append(dict(scope=sid, rule=rule['id'], append_to=key, at=at))
                    continue
                if 'task' in effect:
                    task = _record(bp['semantic_tasks'], effect['task'])
                    if self.on_task is not None:
                        self.on_task(sid, rule, task, local, frame, values, at, self.active_routes)
                        continue
                    raise SemanticRequired(dict(scope=sid, rule=rule['id'], task=task['id'],
                                                execution=task['execution']))
                transform = _record(bp['transforms'], effect['transform'])
                key = transform['selector']
                _check(key in local['selections'], 'unbound transform selection')
                ref = dict(id=sid, gen=self.runtime._refs[sid][1])
                local['selections'][key] = transforms.apply(transform, local['selections'][key], scope=ref)
                self.events.append(dict(scope=sid, rule=rule['id'], transform=transform['id'], at=at))
        # All guards for this item see its pre-state. Never trigger on a partial tuple.
        if updates:
            if self.before_bind is not None:
                self.before_bind(sid)
            return self.assign(sid, updates, values)
        return values
