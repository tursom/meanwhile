"""Durable scope execution. Store transactions never span a semantic inference."""

from contextlib import contextmanager, nullcontext, suppress
from copy import deepcopy
from threading import RLock
from time import monotonic
from typing import Callable

from compiler import canonical

from .host import HostError
from .programs import programs_cid
from .runtime import Conflict, Runtime, SemanticRequired, _check, _copy_json, _record
from .tasks import (BadProposal, BarrierPending, Blocked, Contract, Deliveries, barrier, freeze, reduce_proposal,
                    subject_view, task_key)
from .waves import Waves


def _execution():
    return dict(pending=[], resolved={}, narrative={})


def _validate_execution(execution):
    _check(type(execution) is dict and execution.keys() == {'pending', 'resolved', 'narrative'} and
           type(execution['pending']) is list and type(execution['resolved']) is dict,
           'invalid execution root')


def _candidate(snapshot, changed):
    # Roots have independent canonical budgets; don't serialize the whole world.
    return (snapshot['head'], snapshot['revision'], canonical.digest(snapshot['meta']),
            canonical.digest(snapshot['execution']),
            {sid: canonical.digest(snapshot['state'][sid]) for sid in changed})


def check_dependencies(pending, accesses):
    """Check local resources; do not expand ordinary social edges."""
    for scope, reads, writes in accesses:
        barrier(pending, scope, reads=reads, writes=writes)


def _check_barriers(snapshot, command, routes):
    scope = command['scope']
    pending = snapshot['execution']['pending']
    if 'domain_private' in snapshot['state'][scope]:
        raise Blocked('use the mounted domain adapter for this scope')
    # Simple local inputs can commute. Dynamic selectors or cascading rules
    # conservatively reserve the receiving scope, not the entire branch.
    accesses = [(scope, None, ()) if command['op'] == 'share' else (scope, (), None)]
    accesses.extend((routes[i]['source'], None, ()) for i in command.get('routes', ()))
    check_dependencies(pending, accesses)


def _apply_result(local, task, record, result):
    # The contract has validated all fields. A proposal is never an operation.
    target, = task['writes']
    entry = {'logical_event': record['event'], 'at': record['at'], 'result': subject_view(result)}
    if isinstance(task['reducer'], dict):
        local.setdefault('journals', {}).setdefault(target, []).append(entry)
    else:
        local.setdefault('interpretations', {}).setdefault(target, []).append(entry)


class PreparedTurn:
    """Request-local working copy. Only a trusted adapter may inspect candidates."""

    def __init__(self, lock, view, project, blocks, publish):
        self._lock = lock
        self._view, self._project = view, project
        self._blocks, self._publish = blocks, publish
        self._reads = set()

    def _active(self):
        if self._publish is None:
            raise Conflict('prepared turn no longer active')

    @property
    def candidate_blocks(self) -> list[str]:
        with self._lock:
            self._active()
            return self._blocks.copy()

    def project(self) -> dict:
        with self._lock:
            self._active()
            view = self._view
            reads = self._reads

            def read_scope(scope):
                if view is None:
                    raise Conflict('projection ended')
                result = view(scope)
                reads.add(scope)
                return result

            try:
                facts = self._project(read_scope)
                _check(type(facts) is dict, 'expected turn projection')
                return _copy_json(facts)
            except BaseException:
                self.discard()
                raise
            finally:
                # An escaped reader must not keep the working graph alive.
                view = None

    def discard(self):
        with self._lock:
            self._view = self._project = self._blocks = self._publish = self._reads = None

    def _consume(self, store, branch, revision, *, stage=False):
        with self._lock:
            self._active()
            publish, reads = self._publish, self._reads
            # Consume before validation: even failed publications are terminal.
            self.discard()
            return publish(store, branch, revision, reads, stage=stage)

    def publish(self, store, branch, revision):
        return self._consume(store, branch, revision)

    def stage(self, store, branch, revision):
        """Trusted external CAS only. Encode the candidate, then enter the
        returned one-shot context around the actual compare-and-publish.
        """
        return self._consume(store, branch, revision, stage=True)


class PersistentRuntime:
    """A branch-bound execution session with disposable local delivery credentials."""

    def __init__(self, ir, authority, store, branch, *, contracts=None, deliveries=None,
                 max_attempts=3, window=10, programs=None, telemetry=None):
        self._engine = Runtime(ir, authority, programs=programs)
        self.store, self.branch = store, branch
        self._authority = authority
        self._artifact = self._engine._ir['artifact_digest']
        self._contracts = dict(contracts or {})
        self._deliveries = deliveries or Deliveries()
        self._lock = RLock()
        _check(type(max_attempts) is int and 1 <= max_attempts <= 100, 'invalid retry limit')
        _check(type(window) is int and 1 <= window <= 256, 'invalid dispatch window')
        self._attempts, self._window = max_attempts, window
        self._telemetry = telemetry

    @classmethod
    def create(cls, ir, authority, store, branch='main', *, initial=None, meta=None, **options):
        session = cls(ir, authority, store, branch, **options)
        initial_engine = Runtime(ir, authority, initial=initial, programs=session._engine._programs)
        topology = dict(scopes=initial_engine._ir['meta_topology']['scopes'],
                        programs_cid=programs_cid(session._engine._programs),
                        bindings=_copy_json({} if meta is None else meta))
        if session._engine._protected:
            topology['contribution_scopes'] = sorted(session._engine._protected)
        store.create(branch, session._artifact, initial_engine._state, _execution(), topology)
        return session

    @classmethod
    def open(cls, ir, authority, store, branch='main', **options):
        session = cls(ir, authority, store, branch, **options)
        session._load()
        return session

    def _load(self, head=None):
        snapshot = self.store.load(self.branch, head=head)
        if snapshot['artifact'] != self._artifact:
            raise PermissionError('different assembly')
        if snapshot['meta'].get('programs_cid') != programs_cid(self._engine._programs):
            raise PermissionError('different graph program bindings')
        _check(snapshot['state'].keys() == self._engine._refs.keys(), 'scope map changed')
        _check(snapshot['meta'].get('contribution_scopes', []) == sorted(self._engine._protected),
               'protected scope bindings changed')
        for sid, policies in self._engine._protected.items():
            ledgers = snapshot['state'][sid].get('contributions')
            _check(type(ledgers) is dict and ledgers.keys() == policies.keys(), 'missing contribution ledger')
        _validate_execution(snapshot['execution'])
        return snapshot

    def _restore(self, snapshot):
        return self._engine._at_snapshot(snapshot)

    @property
    def revision(self):
        return self._load()['revision']

    @property
    def head(self):
        return self._load()['head']

    def view(self, scope, *, head=None):
        return self._restore(self._load(head)).view(scope)

    def recall(self, scope, name, seeds):
        return self._restore(self._load()).recall(scope, name, seeds)

    def preview(self, commands):
        snapshot = self._load()
        engine = self._restore(snapshot)
        def check(command):
            _check_barriers(snapshot, command, engine._routes)
        return engine._run(commands, None, before_command=check)

    def _policy(self, task):
        policy = self._contracts.get(task['contract_ref'])
        if not isinstance(policy, Contract):
            raise PermissionError('no trusted reducer for this contract')
        return policy

    def _valid(self, record):
        sid = record['scope']
        self._engine._authorize([sid], record['routes'], write=True)
        if (sid, record['gen']) != self._engine._refs[sid] or record['artifact'] != self._artifact:
            raise PermissionError('stale task scope')
        task = _record(self._engine._plans[sid]['semantic_tasks'], record['task'])
        policy = self._policy(task)
        if (policy.ref, policy.version) != (record['contract'], record['version']):
            raise PermissionError('stale task contract')
        return task, policy

    def _key(self, record):
        return task_key(self.store.save_id, self.branch, record)

    def _revalidate(self, settled, host, *, legacy):
        # Include resumed barriers, but never check unrelated assembly contracts.
        contracts = set()
        for record in settled:
            self._valid(record)
            contracts.add((record['contract'], record['execution']))
        if not contracts:
            return
        check = getattr(host, 'check', None)
        if check is None and legacy:
            return  # Older synchronous adapters predate Host.check.
        if not callable(check):
            raise HostError('contract check unavailable')
        for ref, level in contracts:
            contract = check(ref)
            if getattr(contract, 'execution', None) != level:
                raise HostError('contract execution changed')

    def _publish(self, snapshot, changed):
        if not self._engine._protected.keys().isdisjoint(changed):
            raise PermissionError('protected scope requires a prepared turn')
        return self.store.publish(self.branch, snapshot['revision'], snapshot['state'],
                                  snapshot['execution'], snapshot['meta'], changed=changed)

    def _guard(self, commands=()):
        guard = getattr(self._authority, 'guard', None)
        return guard(commands) if guard else nullcontext()

    def _issue(self, record, snapshot, *, retry=False):
        self._valid(record)
        return self._deliveries.issue(record, self._key(record), self.branch,
                                      snapshot['delivery_revision'], retry=retry)

    def _resolve(self, record, lease, normalized, local, execution):
        task, policy = self._valid(record)
        reduced = reduce_proposal(policy, record, normalized)
        _apply_result(local, task, record, reduced)
        execution['resolved'][lease.key] = dict(digest=canonical.digest(normalized), result=reduced,
            scope=record['scope'], gen=record['gen'], artifact=self._artifact, task=record['task'],
            routes=record['routes'], contract=record['contract'], version=record['version'])

    def commit(self, commands, *, expected_revision, defer=False, host=None):
        """defer=True is an explicit assertion that no current output needs these replies."""
        publish = self.prepare(commands, expected_revision=expected_revision, defer=defer, host=host)
        return publish(self.store, self.branch, expected_revision)

    def prepare(self, commands, *, expected_revision, defer=False, host=None):
        """Resolve outside SQL. Invoke the callback after play/append inside store.bind."""
        return self._prepare(commands, expected_revision, defer, host, None).publish

    def prepare_turn(self, commands, *, expected_revision, host,
                     project: Callable[[Callable[[str], dict]], dict]) -> PreparedTurn:
        """Resolve once outside SQL; the host binds the audience and validates the text."""
        _check(callable(project), 'expected trusted turn projector')
        return self._prepare(commands, expected_revision, False, host, project)

    def _prepare(self, commands, expected_revision, defer, host, project):
        _check(type(defer) is bool and not (defer and host is not None), 'ambiguous task routing')
        bound_store, bound_branch = self.store, self.branch
        start = monotonic()
        turn = None
        if self._telemetry is not None:
            with suppress(Exception):
                turn = self._telemetry.start_turn(expected_revision + 1)
        snapshot = self._load()
        if snapshot['revision'] != expected_revision:
            raise Conflict('stale revision')
        engine = self._restore(snapshot)
        execution = snapshot['execution']
        pending = execution['pending']
        commands = _copy_json(commands)
        _check(type(commands) is list, 'expected command batch')
        with self._guard(commands):
            self._engine._authorize(())
        event = canonical.digest([snapshot['head'], commands])
        ordinal = 0
        changed = set()
        narrative = []
        waves = Waves(self, host, snapshot, turn)

        def resume(batch):
            if not pending or host is None:
                return
            # The existing command barrier is whole-scope, including route sources.
            touched = {c['scope'] for c in batch}
            touched.update(engine._routes[i]['source'] for c in batch for i in c.get('routes', ()))
            blocked = [r for r in pending if r['scope'] in touched]
            if not blocked:
                return
            if any(r['execution'] != 'isolated' or r['status'] != 'pending' for r in blocked):
                raise BarrierPending([r['id'] for r in blocked])
            for record in blocked:
                sid = record['scope']
                if 'domain_private' in snapshot['state'][sid]:
                    raise Blocked('use the mounted domain adapter for this scope')
                self._valid(record)
            for record in blocked:
                sid = record['scope']
                waves.add(record, snapshot['state'][sid])
                changed.add(sid)
            waves.flush()
            pending[:] = [r for r in pending if r['scope'] not in touched]

        def check(command):
            _check_barriers(snapshot, command, engine._routes)
            # Explicit task invocations declare slot-level accesses at capture.
            if command['op'] != 'invoke' or any('transform' in e for e in _record(
                    engine._plans[command['scope']]['rules'], command['rule'])['effects']):
                waves.before_access(command['scope'], writes=None)
            for i in command.get('routes', ()):
                waves.before_access(engine._routes[i]['source'], reads=None)
            changed.add(command['scope'])

        def capture(sid, rule, task, local, frame, values, at, routes):
            nonlocal ordinal
            barrier(pending, sid, reads=task['reads'], writes=task['writes'])
            if task['execution'] == 'contextual':
                waves.flush()
            else:
                waves.before_access(sid, reads=task['reads'], writes=task['writes'])
            policy = self._policy(task)
            bp = engine._plans[sid]
            projection = _record(bp['projections'], task['projection'])
            reducer = task['reducer']
            transform = _record(bp['transforms'], reducer) if type(reducer) is str else None
            if transform and transform.get('mode') == 'semantic_reconstruct':
                selection = local['selections'].get(transform['selector'], {})
                _check(type(selection.get('summary')) is str and selection['summary'], 'missing retained stub')
                # Explicit reconstruction never borrows the originating frame or the execution log.
                stimulus = {'summary': selection['summary']}
            elif frame is None:
                from .projection import _evaluate
                if _evaluate(projection['eligibility_ast'], local['fields'], values) is not True:
                    raise PermissionError('task projection not eligible')
                allowed = projection['levels'][0]['fields']
                stimulus = {k: local['fields'][k] for k in allowed if k in local['fields']}
            else:
                allowed = projection['levels'][0]['fields']
                stimulus = {name: frame[name] for name in allowed if name in frame}
            payload = freeze(policy, task, stimulus=stimulus)
            ordinal += 1
            record = dict(event=event, ordinal=ordinal, scope=sid, gen=engine._refs[sid][1],
                          artifact=self._artifact, at=at, task=task['id'], rule=rule['id'],
                          reads=task['reads'], writes=task['writes'], contract=policy.ref,
                          version=policy.version, routes=list(routes), execution=task['execution'],
                          payload=payload, projection_cid=canonical.digest(payload), failures=0,
                          max_output_tokens=task['limits']['max_output_tokens'], status='pending')
            record['id'] = self._key(record)
            if defer:
                pending.append(record)
                return
            if host is None:
                raise SemanticRequired(dict(scope=sid, rule=rule['id'], task=task['id'], execution=task['execution']))
            if task['execution'] == 'isolated':
                waves.add(record, local)
                return
            if self.store._db.in_transaction:
                raise RuntimeError('cannot run inference in a database transaction')
            envelope = self._issue(record, snapshot, retry=True)
            token = envelope['delivery_token']
            try:
                draft = host.piggyback(envelope)
                blocks = draft.narrative_blocks
                if type(blocks) is not list or not all(type(s) is str for s in blocks):
                    raise BadProposal('invalid narrative blocks')
                if blocks and narrative:
                    raise BadProposal('multiple narrative sources')
                narrative.extend(blocks)
                lease = self._deliveries.accept(token, self.branch, snapshot['delivery_revision'], task['execution'])
                self._resolve(record, lease, lease.normalize(draft.proposal), local, execution)
                waves.settled.append(record)
            finally:
                self._deliveries.cancel(token)

        def before_bind(sid):
            # A task may have been captured earlier in this very window.
            barrier(pending, sid, writes=None)
            waves.before_access(sid, writes=None)

        receipt = engine._run(commands, expected_revision, before_bind=before_bind,
                              on_task=capture if defer or host is not None else None, before_command=check,
                              before_batch=resume, after_batch=waves.flush)
        snapshot['state'] = engine._state
        # Only the legacy callback records A. A native turn owns its validated text.
        if narrative and project is None:
            execution['narrative'][event] = _copy_json(narrative)
        routes = {i for command in commands for i in command.get('routes', [])}
        sealed = _candidate(snapshot, changed) if engine._protected else None

        def check_write(branch, candidate, dirty):
            if branch != bound_branch or dirty != changed or _candidate(candidate, dirty) != sealed:
                raise Conflict('protected candidate changed')

        @contextmanager
        def checked(store, branch, revision, reads):
            with self._guard(commands):
                if (store is not bound_store or self.store is not bound_store or branch != bound_branch
                        or self.branch != bound_branch or type(revision) is not int or revision != expected_revision):
                    raise Conflict('stale or foreign publication')
                current = self._load()
                if current['revision'] != revision or current['head'] != snapshot['head']:
                    raise Conflict('stale or foreign publication')
                self._engine._authorize(changed, routes, write=True)
                if reads:
                    self._engine._authorize(reads)
                self._revalidate(waves.settled, host, legacy=project is None)
                permit = nullcontext()
                if sealed is not None:
                    check_write(branch, snapshot, changed)
                    if hasattr(store, '_prepared_write'):
                        permit = store._prepared_write(check_write)
                with permit:
                    yield

        def publish(store, branch, revision, reads, *, stage):
            guard = checked(store, branch, revision, reads)
            if stage:
                return snapshot, frozenset(changed), frozenset(reads), guard
            with guard:
                published = store.publish(branch, revision, snapshot['state'], execution, snapshot['meta'],
                                          changed=changed)
                # A surrounding native transaction may still roll back.
                if turn is not None and not self.store._db.in_transaction:
                    with suppress(Exception):
                        turn.total_turn_ms = (monotonic() - start) * 1000
                        turn.total_commit_count = 1
                        turn.actual_path = 'v8_deferred' if defer else 'v8_synchronous'
                        turn.complete = True
                        self._telemetry.finish_turn(turn)
                        from runtime.trace import CausalStep
                        for record in waves.settled:
                            sid = record['scope']
                            task = _record(engine._plans[sid]['semantic_tasks'], record['task'])
                            result = execution['resolved'][self._key(record)]['result']
                            source = result.get('epistemic_source')
                            self._telemetry.tracer.record(sid, task['writes'][0], CausalStep(
                                turn.turn_id, record['at'], sid, record['execution'], record['rule'], source))
                return dict(receipt, revision=published['revision'], head=published['head'],
                            narrative_blocks=narrative, queued=ordinal if defer else 0)

        return PreparedTurn(self._lock, engine.view, project, narrative, publish)

    def dispatch(self, *, audience='isolated', retry=False, limit=None):
        """Issue at most one window; do not rerun projection or mutate the world."""
        _check(audience in ('isolated', 'contextual') and type(retry) is bool, 'invalid delivery options')
        limit = self._window if limit is None else limit
        _check(type(limit) is int and 0 < limit <= self._window, 'invalid window')
        result = []
        with self._lock, self._guard():
            snapshot = self._load()
            review = False
            for record in snapshot['execution']['pending']:
                if record['execution'] != audience or record['status'] != 'pending':
                    continue
                try:
                    envelope = self._issue(record, snapshot, retry=retry)
                except PermissionError:
                    record['status'] = 'review'
                    review = True
                    continue
                if envelope:
                    result.append(envelope)
                if len(result) == limit:
                    break
            if review:
                try:
                    self._publish(snapshot, set())
                except Exception:
                    for envelope in result:
                        self._deliveries.cancel(envelope['delivery_token'])
                    raise
        return result

    def reply(self, token, proposal, *, audience='isolated'):
        with self._lock, self._guard():
            snapshot = self._load()
            lease = self._deliveries.accept(token, self.branch, snapshot['delivery_revision'], audience)
            execution = snapshot['execution']
            known = execution['resolved'].get(lease.key)
            if known:
                self._valid(known)
                if canonical.digest(lease.normalize(proposal)) != known['digest']:
                    raise BadProposal('conflicting answer to settled call')
                return {'applied': False, 'revision': snapshot['revision']}
            pending = execution['pending']
            record = next((p for p in pending if p['id'] == lease.record_id), None)
            if not record or record['status'] != 'pending' or self._key(record) != lease.key:
                raise PermissionError('task no longer active')
            scope = record['scope']
            state = snapshot['state']
            updated = deepcopy(state[scope])
            try:
                self._valid(record)
                self._resolve(record, lease, lease.normalize(proposal), updated, execution)
                self._valid(record)
            except (ValueError, PermissionError) as exc:
                self._deliveries.cancel(token)
                execution['resolved'].pop(lease.key, None)
                if isinstance(exc, PermissionError):
                    record['status'] = 'review'
                else:
                    record['failures'] += 1
                    if record['failures'] >= self._attempts:
                        record['status'] = 'fault'
                self._publish(snapshot, set())
                raise
            state[scope] = updated
            pending.remove(record)
            published = self._publish(snapshot, {scope})
            return {'applied': True, 'revision': published['revision']}

    def drain(self, host, *, audience='isolated', limit=None):
        if self.store._db.in_transaction:
            raise RuntimeError('cannot run inference in a database transaction')
        envelopes = self.dispatch(audience=audience, limit=limit)
        outcomes = []
        try:
            proposals = (host.infer_batch(envelopes) if audience == 'isolated'
                         else [host.infer(envelope) for envelope in envelopes])
            for envelope, proposal in zip(envelopes, proposals, strict=True):
                token = envelope['delivery_token']
                outcomes.append(self.reply(token, proposal, audience=audience))
        except Exception:
            for unused in envelopes[len(outcomes):]:
                self._deliveries.cancel(unused['delivery_token'])
            raise
        return outcomes

    def fork(self, name, *, expected_revision):
        self.store.fork(self.branch, name, expected_revision)
        return type(self).open(self._engine._ir, self._authority, self.store, name,
                               contracts=self._contracts, programs=self._engine._programs,
                               window=self._window, max_attempts=self._attempts)

    def rewind(self, head, *, expected_revision):
        snapshot = self.store.rewind(self.branch, head, expected_revision)
        if self._telemetry is not None:
            with suppress(Exception):
                self._telemetry.tracer.clear()
        return snapshot['revision']
