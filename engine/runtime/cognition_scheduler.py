"""Trusted V2 conversation barriers. No inference or wall-clock waits in a transaction."""

from copy import deepcopy
from uuid import uuid4

from compiler import canonical
from domains import retained
import native_simulation
import timeline
from simulation import SimulationPipeline
from . import activities, coordination as coord, game, manifestations, tasks
from .persistent import check_dependencies
from .phenomenal import ProjectionRequest
from .subjective_patch import _after, audit_key, check, fields, root


def _empty():
    return dict(window=None, local={}, future=[], ready={})


def stage_window(private, command, settled, node, report):
    """Part of Story.play's candidate: publish the prefix and its gate together."""
    check(not report or (report.get('status') != 'interrupted' and not report.get('director', {}).get('requests')))
    record = deepcopy(private.get(tasks.COGNITION, _empty()))
    before = record['window']
    facts = settled._facts
    minute = facts['world']['elapsed_minutes']
    coord.bump(record)
    if command['op'] == 'activity':
        check((minute == command['at'] or (before or 'selected' in command) and minute < command['at'])
              and report.get('actual_end_time', minute) == minute)
        minute = command['at']
        if 'selected' not in command:
            record['activity_at'] = minute
        record['parked'] = [r for r in record.get('parked', []) if r['at'] > minute]
        record['activity'] = command['activity']
        who = command.get('discovery')
        if who:
            gen = facts['generations']['character:' + who]
            end = private.get(game._root(facts, who) + 'observations/next', 0)
            task, = coord.evaluate(who, gen, minute, end, dependency=dict(result='activity', cause='discovery'))
            cone = coord.accesses(facts, actors=[who], book=record['activity'])
            coord.admit(record, dict(id=command['id'], anchor=node, at=minute, status='suspended', serial=0,
                                    tasks=[dict(task, id=f'{node}:0', epoch=command['epoch'])], answers={}, tail=[], cone=cone))
    elif command['op'] == 'sync':
        check(not before and minute == command['at'])
    elif command['op'] == 'resume':
        before = coord.find(record, command['id'])
        check(before and before['status'] == 'resolved')
        check((minute == before['at'] or before['tasks'][0]['cause'] == 'discovery')
              and all(t['scope'] in before['answers'] for t in before['tasks']))
        from domains.communication import project
        project(command, settled.observations)
        if 'activity' in command:
            record['activity'] = command['activity']
        for key, code in command['feedback'].items():
            record.setdefault('feedback', {})[key] = dict(code=code, node=node, minute=minute)
        record['last_resume'] = dict(id=before['id'], revision=command['revision'])
        record.setdefault('resumes', {})[before['id']] = command['revision']
        coord.drop(record, before)
    elif command['op'] == 'release':
        check(before is None and record['future'] and record['future'][0]['at'] == minute)
        record['future'].pop(0)
    else:
        check(command['op'] == 'suspend' and not record['future'])
        through = command['through']
        audience = settled.observations.get(through, {})
        pending = []
        for who in command['order']:
            gen = facts['generations']['character:' + who]
            check(who != facts['controlled_id'] and who in audience and audience[who]['generation'] == gen)
            check(audience[who]['precision'] == 'clear')
            base = game._root(facts, who)
            end = private.get(base + 'observations/next', 0) + sum(who in rows for rows in settled.observations.values())
            task, = coord.evaluate(who, gen, minute, end, dependency=dict(result='response', cause='interaction'))
            pending.append(dict(task, id=f'{node}:{len(pending)}', epoch=command['epochs'][who]))
        check(0 < len(pending) <= 16)
        cone = coord.accesses(facts, actors=command['order'], book=record.get('activity'),
                              actions=[*facts['turn']['outcomes'], *command['tail']], broadcast=True)
        coord.admit(record, dict(id=command['id'], anchor=node, at=minute, status='suspended', serial=0,
                                 tasks=pending, answers={}, tail=command['tail'], cone=cone))
    canonical.canonical_bytes(record)
    return record


class CognitionScheduler:
    def __init__(self, applier, branch='main', *, arbitrate=None, resolve_item=None, actions=None, local_uses=None):
        self.api, self.db, self.branch = applier, applier.db, branch
        self.arbitrate, self.resolve_item = arbitrate, resolve_item
        self.channel = applier.communication
        self.actions = self.channel.default_actions() if actions is None else actions
        self.local_uses = self.channel.LOCAL_USES if local_uses is None else local_uses
        self.activities = activities.Activities(self)
        self.sessions = {}
        self._retained = {}

    def _state(self):
        info = self.db.info()
        pos = info['branches'][self.branch]
        return pos, activities.execution_record(self.db, pos['head']) or _empty()

    def status(self):
        return self._state()[1]

    def advance(self, until, *, activity_id=None):
        return SimulationPipeline.advance(self, until, activity_id=activity_id)

    def resume_waiting(self):
        waits = self.status().get('parked', [])
        if not waits:
            return None
        if waits[0]['on']:
            raise tasks.BarrierPending(waits[0]['on'])
        return self.advance(waits[0]['until'])

    def _identity(self, pos, window):
        raw = window['id'], pos['revision'] - window['serial']
        return self._retained.get(raw, raw)

    def undo_window(self, window_id):
        """Undo only a head prefix. Never undo someone else's later publication."""
        check(not self.db.in_transaction)
        pos, record = self._state()
        window = coord.find(record, window_id)
        check(window and pos['head'] == window['anchor'] and not window['answers'])
        parent = self.db._call('read', node=pos['head'], section='record')['parent']
        previous = self.db._call('private_batch', node=parent, keys=[tasks.COGNITION]).get(tasks.COGNITION, _empty())
        keep = {}
        for prior in coord.windows(previous):
            survivor = coord.find(record, prior['id'])
            check(survivor == dict(prior, serial=prior['serial'] + 1))
            keep[prior['id']] = self._identity(pos, survivor)
        check(len(keep) + 1 == len(list(coord.windows(record))))
        self.db.undo(self.branch, pos)
        for prior in coord.windows(previous):
            raw = prior['id'], pos['revision'] + 1 - prior['serial']
            self._retained[raw] = keep[prior['id']]
        for token, (_, identity, _, _) in list(self.sessions.items()):
            if identity[0] == window_id:
                self.api.capture.deliveries.cancel(token)
                del self.sessions[token]

    def _step(self, update):
        check(not self.db.in_transaction)
        pos, record = self._state()
        update(record, timeline.local_reader(self.db, pos['head']))
        coord.bump(record)
        canonical.canonical_bytes(record)

        def apply(before, private):
            private[tasks.COGNITION] = record
            return _after(before), private, {}

        return self.db._manage('cognition.step', dict(digest=canonical.digest(record)), branch=self.branch,
                               expected=pos, request_id=uuid4().hex, preview=False, apply=apply)['result']

    def suspend(self, draft, *, through, responders):
        """Caller declares a mandatory response at the last action of this prefix."""
        check(not self.db.in_transaction and responders and len(set(responders)) == len(responders))
        prefix, tail = native_simulation.cognitive_prefix(draft, through, trigger=self.channel.COMMUNICATE)
        pos, record = self._state()
        check(not record['future'])
        if record['window'] or activities.ongoing(record.get('activity')):
            check(not prefix['minutes'] and all(a['type'] == self.channel.COMMUNICATE for a in draft['actions']))
        view = timeline.local_reader(self.db, pos['head'])
        epochs = {who: canonical.digest(self.api._epoch(who, view.hot['generations']['character:' + who]))
                  for who in responders}
        window = dict(op='suspend', id=uuid4().hex, through=through, tail=tail, order=list(responders), epochs=epochs)
        if record['window']:
            cone = coord.accesses(view.full(), actors=responders, actions=draft['actions'],
                                  book=record.get('activity'), broadcast=True)
            blocked = coord.blockers(record, cone)
            if blocked:
                raise tasks.BarrierPending(blocked)

        def validate_prefix():
            saved = coord.find(self.status(), window['id'])
            for task in saved['tasks']:
                self._freeze(saved, task)

        receipt = self.db.play(prefix, branch=self.branch, expected=pos, request_id=window['id'],
                               cognitive_window=window, validate_prefix=validate_prefix)
        return receipt['result']

    def _freeze(self, window, task):
        scope, gen = task['scope'], task['gen']
        check(canonical.digest(self.api._epoch(scope, gen)) == task['epoch'])
        view = timeline.local_reader(self.db, window['anchor'])
        frozen, graph = self.api.freeze(view, scope, gen, at=window['at'])
        check([frozen.request.minute, frozen.request.causal_seq] == task['causal_watermark'])
        if task['cause'] == 'discovery':
            check(any(kind == 'signal' for _, (kind, _) in frozen.bindings))
        else:
            check(any(kind == 'perception' and seq == frozen.request.causal_seq for _, (kind, seq) in frozen.bindings))
        return frozen, graph

    def _validate(self, task, identity):
        pos, record = self._state()
        window = coord.find(record, identity[0])
        # Only admitted independent steps/answers increment serial. Undo, ABA
        # or checkout on a different branch must never revive an old delivery.
        if (not window or self._identity(pos, window) != identity
                or task not in window['tasks'] or task['scope'] in window['answers']
                or canonical.digest(self.api._epoch(task['scope'], task['gen'])) != task['epoch']):
            raise PermissionError('stale cognitive window')
        return pos, record

    def invalidate_revoked(self):
        """Drop the affected deliveries, never synthesize a response to unblock a task."""
        for token, (task, identity, _, _) in list(self.sessions.items()):
            try:
                self._validate(task, identity)
            except PermissionError:
                self.api.capture.deliveries.cancel(token)
                del self.sessions[token]

    def _lane(self, identity):
        return canonical.digest([self.branch, identity[0]])

    def dispatch(self, *, budget, retry=False, window_id=None):
        check(not self.db.in_transaction and type(budget) is int and budget >= 0)
        self.invalidate_revoked()
        pos, record = self._state()
        w = record['window'] if window_id is None else coord.find(record, window_id)
        if not w or not budget:
            return []
        identity = self._identity(pos, w)
        for token, (_, previous, _, _) in list(self.sessions.items()):
            try:
                self.api.capture.deliveries.accept(token, self._lane(previous), previous[1], 'isolated')
            except PermissionError:
                self.sessions.pop(token, None)
        issued = []
        for task in w['tasks']:
            if task['scope'] in w['answers']:
                continue
            frozen, graph = self._freeze(w, task)
            self._validate(task, identity)
            delivery = self.api.capture.dispatch(frozen, branch=self._lane(identity), revision=identity[1], retry=retry)
            if delivery is None:
                continue
            envelope, sandbox = delivery
            self.api.bind_reader(sandbox, lambda t=task: self._validate(t, identity), frozen, graph)
            self.sessions[sandbox.registry.token] = task, identity, frozen.request, sandbox
            issued.append((task['scope'], envelope, sandbox))
            if len(issued) == budget:
                break
        return issued

    def validate_invocation(self, sandbox):
        token = sandbox.registry.token
        if token not in self.sessions or self.sessions[token][3] is not sandbox:
            raise PermissionError('unknown cognitive delivery')
        task, identity, _, _ = self.sessions[token]
        self._validate(task, identity)
        sandbox.validate_delivery()

    def cancel_invocation(self, sandbox):
        token = sandbox.registry.token
        if token in self.sessions and self.sessions[token][3] is sandbox:
            self.api.capture.deliveries.cancel(token)
            del self.sessions[token]

    def answer(self, token, proposal):
        check(not self.db.in_transaction and type(token) is str and token)
        proposal = canonical.loads(canonical.canonical_bytes(proposal))
        digest = canonical.digest(proposal)
        request_id = 'cognitive-answer:' + canonical.digest(token)
        prior = self.db.receipt(request_id)
        if prior is not None:
            check(prior['branch'] == self.branch and prior['digest'] == digest)
            check(canonical.digest(self.api._epoch(prior['scope'], prior['generation'])) == prior['epoch'])
            self._ancestor(prior)
            return prior
        if token not in self.sessions:
            raise PermissionError('unknown cognitive delivery')
        task, identity, req, sandbox = self.sessions[token]
        deliveries = self.api.capture.deliveries
        deliveries.accept(token, self._lane(identity), identity[1], 'isolated')
        fields(proposal, ['graph_patch', 'action_attempts'])
        _, record = self._validate(task, identity)
        window = coord.find(record, identity[0])
        anchor = window['anchor']
        scope, gen = task['scope'], task['gen']
        base = root(scope, gen)
        audit_path = audit_key(scope, gen)
        original = self.db._call('private_batch', node=anchor, keys=[base + 'graph', audit_path])
        with sandbox._lock:
            attempts = manifestations.prepare(proposal['action_attempts'], original[base + 'graph'],
                                               sandbox.registry.bindings, actions=self.actions, activity=self.activities)
        graph, audit = self.api.prepare_patch(anchor, req, proposal['graph_patch'], sandbox)
        operation = attempts[0]['operation'] if attempts else None
        check((task['cause'] == 'discovery') == (operation == 'activity.Decide'))
        if operation == 'activity.Start':
            check(record.get('activity') and all(a['type'] == self.channel.COMMUNICATE for a in window['tail']))
            if not activities.active(record['activity'], scope):
                graph['activity_plan'] = attempts[0]['arguments']
        stamp = dict(scope=scope, generation=gen, digest=digest, epoch=task['epoch'], window=identity[0])

        def apply(before, private):
            current = private[tasks.COGNITION]
            w = coord.find(current, identity[0])
            check(w['at'] == req.minute and before['generations']['character:' + scope] == gen)
            check(all(private[k] == v for k, v in original.items()))
            check(canonical.digest(self.api._epoch(scope, gen)) == task['epoch'])
            private[base + 'graph'], private[audit_path] = graph, audit
            w['answers'][scope] = attempts
            coord.bump(current)
            if len(w['answers']) == len(w['tasks']):
                w['status'] = 'resolved'
            return _after(before), private, stamp

        with sandbox._lock, deliveries.consuming(token, self._lane(identity), identity[1], 'isolated'):
            pos, _ = self._validate(task, identity)
            result = self.db._manage('cognition.answer', stamp, branch=self.branch, expected=pos,
                                     request_id=request_id, preview=False, apply=apply)['result']
        del self.sessions[token]
        return result

    def _ancestor(self, receipt):
        pos, _ = self._state()
        node, rev = pos['head'], pos['revision']
        while node is not None and node != receipt['node'] and rev > receipt['revision']:
            node = self.db._call('read', node=node, section='record')['parent']
            rev -= 1
        check((node, rev) == (receipt['node'], receipt['revision']))

    def resume(self, window_id):
        check(not self.db.in_transaction)
        pos, record = self._state()
        w = coord.find(record, window_id)
        if w:
            revision = pos['revision'] - w['serial']
        elif window_id in record.get('resumes', {}):
            revision = record['resumes'][window_id]
        else:
            last = record.get('last_resume')
            check(last and last['id'] == window_id)
            revision = last['revision']
        request_id = 'resume:' + canonical.digest([self.branch, window_id, revision])
        prior = self.db.receipt(request_id)
        if prior is not None:
            self._ancestor(prior)
            return prior
        check(w and w['id'] == window_id)
        if w['status'] != 'resolved':
            raise tasks.BarrierPending(t['id'] for t in w['tasks'] if t['scope'] not in w['answers'])
        state = self.db.read(pos['head'])
        if w['tasks'][0]['cause'] == 'discovery':
            state['world']['elapsed_minutes'] = w['at']
        anchor = timeline.local_reader(self.db, w['anchor'])
        command = dict(op='resume', id=window_id, revision=revision, facets={}, feedback={})
        if 'activity' in record:
            command['activity'] = record['activity']
        actions = []
        for i, task in enumerate(w['tasks']):
            who = task['scope']
            check(who != state['controlled_id'] and state['generations']['character:' + who] == task['gen'])
            check(canonical.digest(self.api._epoch(who, task['gen'])) == task['epoch'])
            for attempt in w['answers'][who]:
                if attempt['operation'] == 'activity.Start':
                    self.activities.start(command['activity'], state, task, attempt['arguments'])
                    continue
                if attempt['operation'] == 'activity.Decide':
                    self.activities.decide(command['activity'], state, task, attempt['arguments']['choice'])
                    continue
                action = manifestations.settle_attempt(state, anchor, task, attempt, f'cognitive_reply_{i}',
                                                       command, self.arbitrate, self.resolve_item, actions=self.actions)
                if action is not None:
                    actions.append(action)
        for task in w['tasks']:
            check(canonical.digest(self.api._epoch(task['scope'], task['gen'])) == task['epoch'])
        draft = dict(input='[继续交互]', narration='交互继续。', minutes=0, actions=actions + w['tail'])
        return self.db.play(draft, branch=self.branch, expected=pos, request_id=request_id,
                            cognitive_window=command)['result']

    def enqueue(self, at, action):
        """External arrival in world time, not an observation at the suspended cut."""
        def update(record, view):
            check(type(at) is int and at > view.now and action['type'] == self.channel.COMMUNICATE)
            check(not activities.ongoing(record.get('activity')))
            check(len(record['future']) < 64)
            record['future'].append(dict(at=at, action=action))
            record['future'].sort(key=lambda event: event['at'])
        return self._step(update)

    def release_next(self):
        pos, record = self._state()
        if record['window']:
            raise tasks.Blocked('resolve the earlier interaction first')
        event = record['future'][0]
        now = self.db.read(pos['head'], 'world', 'elapsed_minutes')
        check(event['at'] >= now)
        draft = dict(input='[到达]', narration='传来人声。', minutes=event['at'] - now, actions=[event['action']])
        return self.db.play(draft, branch=self.branch, expected=pos, request_id=uuid4().hex,
                            cognitive_window=dict(op='release'))['result']

    def advance_local(self, scope, minutes, *, activity):
        """Closed local activities only: no shared objects, movement or emissions."""
        check(type(minutes) is int and 0 < minutes <= 1440)
        def update(record, view):
            window = record['window']
            check(window is not None and scope != view.hot['controlled_id'])
            for pending in coord.windows(record):
                check_dependencies(pending['tasks'], [(scope, (), ['activity'])])
            activities.check_local(record.get('activity'), scope, activity, self.local_uses)
            generation = view.hot['generations']['character:' + scope]
            self.api._epoch(scope, generation)
            key = root(scope, generation)
            local = record['local'].setdefault(key, dict(at=view.now, elapsed={}))
            local['at'] = max(view.now, local['at']) + minutes
            local['elapsed'][activity] = local['elapsed'].get(activity, 0) + minutes
        return self._step(update)

    def schedule(self, scope, *, minute=None, watch_field=None):
        """Only receiver-local observable fields, never a Director's arbitrary node."""
        check((minute is None) != (watch_field is None))
        def update(record, view):
            gen = view.hot['generations']['character:' + scope]
            self.api._epoch(scope, gen)
            graph = view.get(root(scope, gen) + 'graph')
            check(retained.cognition_policy(graph) == retained.SCOPED)
            if minute is not None:
                check(type(minute) is int and minute >= view.now)
                trigger = dict(minute=minute)
            else:
                check(watch_field == 'perception')
                trigger = dict(watch_field=watch_field, baseline=view.get(game._root(view.hot, scope) + 'observations/next') or 0)
            record['ready'][root(scope, gen)] = trigger
        return self._step(update)

    def opportunities(self, scope, *, idle=False):
        pos, record = self._state()
        view = timeline.local_reader(self.db, pos['head'])
        for window in coord.windows(record):
            check_dependencies(window['tasks'], [(scope, ['subjective'], ())])
        gen = view.hot['generations']['character:' + scope]
        self.api._epoch(scope, gen)
        key = root(scope, gen)
        graph = view.get(key + 'graph')
        check(retained.cognition_policy(graph) == retained.SCOPED)
        local = game._root(view.hot, scope)
        end = view.get(local + 'observations/next') or 0
        trigger = record['ready'].get(key, {})
        causes = []
        signals = record.get('activity', {}).get('signals', {}).get(key, [])
        if any(r['minute'] <= view.now for r in signals[graph.get('signal_seen', 0):]):
            causes.append('activity')
        feedback = record.get('feedback', {}).get(key)
        if feedback and feedback['node'] != graph.get('feedback_seen'):
            causes.append('feedback')
        if trigger.get('minute', view.now + 1) <= view.now or trigger.get('baseline', end) < end:
            causes.append('subscription')
        if end > graph['watermark']:
            req = ProjectionRequest(view.root, scope, gen, view.now, end, graph['watermark'])
            marks = view.get(local + 'recognition/visual/1') or {}
            hits = {f'o{marks[f.appearance]}' for f in self.channel.facets(view, local, req, marks.items())
                    if f.appearance in marks}
            if any(t['target'] in hits for t in graph['wake_triggers']):
                causes.append('perception_related')
            if any((target in hits and graph['nodes'].get(source, {}).get('tier') == 'vivid') or
                   (source in hits and graph['nodes'].get(target, {}).get('tier') == 'vivid')
                   for source, _, target in graph['edges']):
                causes.append('association')
            if idle:
                causes.append('reflection')
            if not causes:
                causes.append('unprocessed')
        return coord.evaluate(scope, gen, view.now, end, causes=causes)

    def reflect(self, scope, *, budget, idle=False):
        check(type(budget) is int and budget >= 0 and type(idle) is bool)
        if not budget or not any(t['blocking_mode'] == 'ready' for t in self.opportunities(scope, idle=idle)):
            return None
        return self.api.open(self.branch, scope)
