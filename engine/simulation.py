"""Model, projection and agent adapters for native offstage settlement."""

from contextvars import ContextVar
from copy import deepcopy
import json
import uuid

from pydantic import Field, JsonValue, model_validator

from director import AgentExchange, DirectorCandidate, DirectorConfig, Id, Minute, Strict
from overlay import Overlay, canonical_freeze, thaw


class Profile(Strict):
    tags: list[Id] = Field(default_factory=list, max_length=32)
    sensitivity: dict[Id, float] = Field(default_factory=dict, max_length=32)
    scopes: list[Id] = Field(default_factory=list, max_length=16)


class Scheduled(Strict):
    task_id: Id
    due_time: Minute
    event: dict[str, JsonValue]
    requires_player_decision: bool = False
    reason: str = Field(default='需要玩家决定', min_length=1, max_length=256)
    followups: list['Scheduled'] = Field(default_factory=list, max_length=32)

    @model_validator(mode='after')
    def validate_task(self):
        from causality import CausalEvent
        if self.event.get('valid_time', self.due_time) != self.due_time:
            raise ValueError('计划事件的生效时间必须等于到期时间')
        try:
            CausalEvent(**{**self.event, 'valid_time': self.due_time})
        except TypeError as exc:
            raise ValueError('计划事件字段无效') from exc
        if any(child.due_time <= self.due_time for child in self.followups):
            raise ValueError('二级任务必须晚于父任务')
        return self


class SimulationEdits(Strict):
    field_types: dict[Id, dict[str, JsonValue]] = {}
    fields: list[dict[str, JsonValue]] = []
    profiles: dict[Id, Profile] = {}
    events: list[dict[str, JsonValue]] = []
    schedule: list[Scheduled] = []
    director_config: DirectorConfig | None = None
    director_replies: dict[Id, dict[str, JsonValue] | None] = Field(default_factory=dict, max_length=32)


def entity_context(store, target, minute):
    from constraints import ConstraintEngine
    from macro import MacroFieldEngine
    profile = store.get('profiles/' + target) or {}
    chain = [target]
    if target.startswith('scene:'):
        scene = store.get('scenes/' + target[6:])
        while scene and scene.get('parent'):
            parent = 'scene:' + scene['parent']
            if parent in chain:
                raise ValueError('场景层级循环')
            chain.append(parent)
            scene = store.get('scenes/' + scene['parent'])
    scopes = list(dict.fromkeys(['world', *profile.get('scopes', ()), *reversed(chain)]))
    effective = MacroFieldEngine().evaluate_entity_context(
        store, scopes, frozenset(profile.get('tags', ())), minute, profile.get('sensitivity'))
    return {'target': target, 'minute': minute, 'fields': effective,
            'constraints': ConstraintEngine().resolve_effective_constraints(store, target)}


def _apply(store, edits):
    child = store.fork_child()
    for key, value in edits.items():
        if value is None:
            child.delete(key)
        else:
            child.put(key, value)
    child.merge_into_parent()


def _native(store, op, *, adapter=None, **data):
    from meanwhile_native import simulation, simulation_plan
    from causality import ImmutableFactConflict
    raw = json.dumps({'op': op, **data}, ensure_ascii=False, allow_nan=False)
    try:
        result = json.loads(simulation(raw) if adapter is None else simulation_plan(raw, adapter))
    except ValueError as exc:
        if str(exc).startswith('Conflicting event_id:'):
            raise ImmutableFactConflict(str(exc)) from exc
        raise
    if edits := result.pop('edits'):
        _apply(store, edits)
    return result


class _Window:
    """Adapt lazy snapshot reads, domain projections and agent calls for Rust."""

    def __init__(self, store, evolution=None, generator=None, version=None, player_input=None):
        self.base = store
        self.domain = store.fork_child()
        self.evolution, self.generator = evolution, generator
        self.version, self.player_input = version, player_input
        self.reason = None

    def run(self):
        if self.evolution:
            from domains.evolution import native
            forecast = native(deepcopy(self.evolution), self.minutes)
            if forecast['interrupted']:
                self.end, self.reason = forecast['actual_until'], forecast['reason']

    def __call__(self, raw):
        return json.dumps(self._adapt(json.loads(raw)), ensure_ascii=False, allow_nan=False)

    def _adapt(self, msg):
        op = msg['op']
        if op == 'get':
            value = thaw(self.base.get(msg['key']))
            if msg['key'] == 'simulation/config':
                return DirectorConfig.model_validate(value or {}).model_dump()
            return value
        if op == 'scan':
            rows = {}
            for key, value in self.base.scan_prefix(msg['prefix']):
                if key > msg['upper']:
                    break
                rows[key] = thaw(value)
            return rows
        if op == 'forecast':
            self.target = self.end = msg['target']
            self.run()
            return dict(interrupted=self.reason is not None, reason=self.reason, actual_until=self.end)
        if op == 'identity':
            return AgentExchange.identity((self.version, self.player_input, self.target), msg['payload'])
        if op == 'generate':
            try:
                proposal = getattr(self.generator, 'generate_beat', self.generator)(msg['payload'])
                json.dumps(proposal, allow_nan=False)
                return proposal
            except Exception:
                return None
        if op == 'begin':
            self.domain = self.domain.fork_child()
        elif op == 'finish':
            if msg['accept']:
                self.domain.merge_into_parent()
            self.domain = self.domain.parent
        elif op == 'context':
            return entity_context(self.domain, msg['target'], msg['time'])
        elif op == 'event':
            from causality import _event
            event = _event(msg['event'], msg['event']['recorded_at'])
            return thaw(canonical_freeze(event))
        elif op == 'candidate':
            return DirectorCandidate.model_validate(msg['spec']).model_dump()
        elif op == 'project':
            from causality import CausalEvent, _project_specs
            event = CausalEvent(**msg['event'])
            # Belief projections require the admitted source. Only domain
            # indexes, never this temporary source, go back to the planner.
            self.domain.put('causal/events/' + event.event_id, event)
            child = self.domain.fork_child()
            _project_specs(child, event, candidates=False)
            child.merge_into_parent()
            return child.edits()
        elif op == 'macro':
            from macro import MacroFieldEngine
            macro = MacroFieldEngine()
            child = self.domain.fork_child()
            for key, spec in msg['field_types'].items():
                macro.declare(child, key, spec)
            for interval in msg['fields']:
                macro.add(child, interval)
            for target, profile in msg['profiles'].items():
                child.put('profiles/' + target, profile)
                entity_context(child, target, msg['time'])
            child.merge_into_parent()
            return child.edits()
        elif op == 'admit':
            from constraints import ConstraintEngine
            menu, target = msg['menu'], msg['target']
            names = menu if menu is not None else [r['value'] for r in
                ConstraintEngine.resolve_effective_constraints(self.domain, target)
                if r['predicate'] in ('menu', 'menu_contains')]
            facts = [dict(target_id=target, kind='HARD', granularity='point', valid_from=msg['time'],
                          predicate='menu', op='not_contains' if menu is None else 'contains', value=name)
                     for name in names]
            ConstraintEngine.validate_retroactive_admission(self.domain, facts)
        else:
            raise RuntimeError(f'Unknown simulation adapter request: {op}')


class InterruptedDraft(dict):
    """Only the planner may include already-effective scene changes at a breakpoint."""


# Story.play owns publication and accepts JSON only. Pass the local generator
# and capture the actual preview exactly once, outside the serialized intent.
_execution = ContextVar('simulation_execution', default=None)


class SimulationPipeline:
    MACRO_SKIP_THRESHOLD = 7 * 1440

    @staticmethod
    def horizon(start, target, *, activity=None, timers=(), deadlines=()):
        """Earliest deterministic boundary; the native planner may shorten it further."""
        bounds = [target, *(t for t in deadlines if t > start)]
        bounds.extend(t['due'] for t in timers if t['due'] > start)
        if activity:
            if activity['events']:
                bounds.append(activity['events'][0]['at'])
            for entity in activity['entities'].values():
                if entity['status'] == 'active':
                    plan = entity['plan']
                    bounds.extend((plan['deadline'], plan['checkpoints'][0]['at']))
        return min(bounds)

    @classmethod
    def advance(cls, host, until, *, activity_id=None):
        """Publish one verified prefix per boundary, without holding a transaction across prefixes."""
        from runtime import coordination, tasks
        result = None
        while True:
            pos, record = host._state()
            local = bool(record['window'])
            book = record.get('activity')
            if local and (not book or activity_id is None and any(w['tasks'][0]['cause'] == 'discovery'
                                                                 for w in coordination.windows(record))):
                raise tasks.Blocked('pending cognitive window')
            state = host.db.read(pos['head'])
            world = state['world']['elapsed_minutes']
            now = max(world, record.get('activity_at', 0))
            if activity_id is not None:
                a = (book or {}).get('entities', {}).get(activity_id)
                if not a or a['status'] != 'active':
                    raise tasks.Blocked('activity is not independently runnable')
                cursor = a['committed_until']
                if type(until) is not int or until < cursor:
                    raise ValueError('invalid activity time')
                if until == cursor:
                    return result
                at = cls.horizon(cursor, until, activity=dict(entities={activity_id: a}, events=[]))
                if record['future'] or any(e['at'] <= at for e in book['events']) or any(t['due'] <= at for t in state['pending']):
                    raise tasks.Blocked('shared event requires coordinated advancement')
                result, stop = host.activities.step(pos, record, state, at, until, activity_id)
                if stop or at == until or host.status()['activity']['entities'][activity_id]['status'] != 'active':
                    return result
                continue
            if type(until) is not int or until < now:
                raise ValueError('invalid target time')
            entities = (book or {}).get('entities', {})
            frontier = max((a['committed_until'] for a in entities.values()), default=now)
            if frontier > now:
                if until < frontier or local:
                    raise tasks.Blocked('synchronize independent activity prefixes first')
                lagging = next((key for key, a in entities.items() if a['status'] == 'active'
                                and a['committed_until'] < frontier), None)
                if lagging:
                    result = cls.advance(host, frontier, activity_id=lagging)
                    if host.status()['window']:
                        return result
                    continue
                now = frontier
            if not local and world < now:
                draft = dict(input='[同步]', narration='时间流逝。', minutes=now - world, simulation={})
                result = host.db.play(draft, branch=host.branch, expected=pos, request_id=uuid.uuid4().hex,
                                           cognitive_window=dict(op='sync', at=now))['result']
                continue
            if record['future']:
                if record['future'][0]['at'] > until:
                    raise tasks.Blocked('pending external arrival')
                result = host.release_next()
                continue
            if until == now:
                return result
            at = cls.horizon(now, until, activity=book, timers=state['pending'])
            if at <= now or local and any(t['due'] <= at for t in state['pending']):
                raise tasks.Blocked('unscoped timer requires global synchronization')
            if book:
                result, interrupted = host.activities.step(pos, record, state, at, until)
            else:
                draft = dict(input='[等待]', minutes=at - now)
                if host.db.binding is None:
                    draft.update(narration='时间流逝。', simulation={})
                result = host.db.play(draft, branch=host.branch, expected=pos, request_id=uuid.uuid4().hex)['result']
                interrupted = result.get('simulation', {}).get('status') == 'interrupted'
            if interrupted or at == until:
                return result

    def plan(self, view, turn, node_id, *, generator=None, dry_run=True, agent_version=None):
        request = view.rules.turn.model_validate(turn)
        store = Overlay(view, root_hash=view.root) if hasattr(view, 'scan_prefix') else Overlay(None, view.store, view.root)
        return self.plan_overlay(store, view.hot, view.now,
                                 request, turn, node_id, generator=generator,
                                 dry_run=dry_run, agent_version=agent_version)

    @staticmethod
    def plan_overlay(store, hot, start, request, turn, node_id, *, generator=None,
                     dry_run=True, agent_version=None):
        """Plan a validated turn against one snapshot; publication belongs to the caller."""
        execution = _execution.get()
        if execution is not None:
            _execution.set(None)  # nested turns, including generator callbacks, are independent
            generator, agent_version = execution['generator'], execution['version']
        adapter = _Window(store, hot.get('evolution'), generator, agent_version, request.input)
        adapter.minutes = request.minutes
        payload = dict(start=start, node=node_id, controlled_id=hot['controlled_id'],
                       threshold=SimulationPipeline.MACRO_SKIP_THRESHOLD, dry_run=dry_run,
                       agent_version=agent_version, generator=generator is not None,
                       evolution=bool(adapter.evolution),
                       turn={k: v for k, v in turn.items() if k != 'simulation'},
                       simulation=(request.simulation or SimulationEdits()).model_dump())
        result = _native(store, 'plan', adapter=adapter, **payload)
        draft, report = result['draft'], result['report']
        if report['status'] == 'interrupted':
            draft = InterruptedDraft(draft)
        if execution is not None:
            execution.update(draft=draft, report=report)
        return store, draft, report

    def execute_turn(self, branch_name, target_time, timeline, generator=None, dry_run=False, *, turn=None,
                     agent_version=None, review=None, recorder=None):
        from meanwhile_native import ConflictError
        db = timeline
        info = db.catalog(branch_name or None)
        branch = branch_name or info['active']
        expected = info['branches'][branch]
        now = db.read(expected['head'], 'world', 'elapsed_minutes')
        if target_time is not None and (type(target_time) is not int or target_time < now):
            raise ValueError('目标时间无效')
        if turn is None:
            if target_time is None:
                raise ValueError('需要目标时间或完整回合')
            turn = {'minutes': target_time - now, 'input': '等待', 'narration': '时间流逝。'}
        if target_time is not None and turn.get('minutes') != target_time - now:
            raise ValueError('目标时间与回合时长不符')
        if not dry_run and generator is not None and getattr(db, 'in_transaction', False):
            raise ValueError('外部生成器不能在写事务内运行')
        if recorder is not None:
            raise ValueError('绑定回合请使用带作用域的 Story.play')
        if review is not None:
            turn = review.envelope.model_dump(exclude_none=True)
            agent_version = review.version
        elif 'advance' not in turn and 'protocol' not in turn:
            turn = {'simulation': {}, **turn}
        execution = dict(generator=generator, version=agent_version)
        token = _execution.set(execution)
        try:
            receipt = db.play(turn, branch=branch, expected=expected, request_id='simulation-' + uuid.uuid4().hex,
                              preview=dry_run, agent_version=agent_version)
        except ConflictError as exc:
            raise ValueError('分支或存档已变化，请重新预演') from exc
        finally:
            _execution.reset(token)
        result = receipt['result']
        report = {**execution.get('report', {}), **result.get('simulation', {})}
        if dry_run:
            return {**report, 'preview': execution.get('draft', turn)}
        node = result['node']
        return {**report, 'node': node, 'root': db._call('read', node=node, section='record')['root']}
