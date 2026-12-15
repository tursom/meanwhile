"""Timeline-bound simulation. Planning is read-only; publishing uses one SQLite writer."""

from copy import deepcopy
from dataclasses import replace
import heapq
from itertools import count

from pydantic import Field, JsonValue, model_validator

from director import AgentExchange, DirectorConfig, GhostDirector, Id, Minute, Strict, WindowCandidate, queue_key
from overlay import Overlay, thaw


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


def _task_key(task):
    return f"@schedule/{task['due_time']:018}/{task['task_id']}"


def _schedule(store, task, now):
    if task['due_time'] <= now:
        raise ValueError('定时事件必须晚于登记时刻')
    key = 'scheduled/' + task['task_id']
    if store.get(key) is not None:
        raise ValueError('定时事件 ID 重复')
    store.put(key, task)
    store.put(_task_key(task), key)


def _check_schedule(store, tasks, node):
    from causality import EventProjector
    # Check proposed chains on a disposable branch; do not publish future facts.
    validation = store.fork_child()
    pending = list(tasks)
    for task in pending:
        pending.extend(task.followups)
    seen = set()
    for task in sorted(pending, key=lambda t: (t.due_time, t.task_id)):
        if task.task_id in seen or store.get('scheduled/' + task.task_id):
            raise ValueError('定时事件 ID 重复')
        seen.add(task.task_id)
        EventProjector().project(validation, {**task.event, 'valid_time': task.due_time}, node)


class _Window:
    """Drain deterministic work through the actual endpoint; never inspect later outcomes."""

    def __init__(self, store, start, end, node, controlled_id, generator, dry_run, exchange):
        self.store = store
        self.start, self.end, self.node = start, end, node
        self.skip = end - start > SimulationPipeline.MACRO_SKIP_THRESHOLD
        self.generator, self.dry_run = generator, dry_run
        self.queue, self.serial = [], count()
        self.pool = {}
        self.reason = None
        self.budget = {'beats_attempted': 0}
        self.executed = []
        self.menu = {}
        config = DirectorConfig.model_validate(thaw(store.get('simulation/config') or {}))
        self.director = GhostDirector(node, controlled_id, config, exchange)

    def push(self, minute, priority, payload):
        if minute <= self.end:
            heapq.heappush(self.queue, (max(minute, self.start), priority, next(self.serial), payload))

    def event(self, raw, tick):
        from causality import EventProjector
        event = {'valid_time': tick, **raw}
        if type(event['valid_time']) is not int or event['valid_time'] > tick:
            raise ValueError('未来事实请登记为定时事件')
        if not EventProjector().project(self.store, event, self.node):
            return
        if event['event_type'] == 'menu_update':
            scene = event.get('location_id')
            menu = event.get('facts', {}).get('menu')
            if event['valid_time'] != tick:
                raise ValueError('历史商品记录不能覆盖当前菜单')
            self.menu.setdefault(scene[6:], {}).update(menu)
        for spec in event.get('projections_spec', []):
            if spec['type'] == 'director_candidate':
                key = spec['candidate_id']
                candidate = self.store.get('director/' + key)
                if candidate['resolved']:
                    if key in self.pool:
                        self.pool[key] = replace(self.pool[key], final_score=0, resolved_at=tick)
                else:
                    self.push(max(tick, candidate['next_eval_minute']), 1, key)

    def task(self, path, tick):
        task = thaw(self.store.get(path))
        self.store.delete(path)
        self.store.delete(_task_key(task))
        self.executed.append(task['task_id'])
        self.event(task['event'], tick)
        for follow in task['followups']:
            _schedule(self.store, follow, tick)
            self.push(follow['due_time'], 0, 'scheduled/' + follow['task_id'])
        if task['requires_player_decision']:
            self.reason = self.reason or task['reason']

    def beat(self, key, tick, window=None):
        candidate = self.store.get('director/' + key)
        reserved = len(self.director.exchange.pending) if self.director.exchange else 0
        if self.budget['beats_attempted'] + reserved >= self.director.config.max_beats_per_commit:
            return
        context = entity_context(self.store, candidate['subgraph_root_id'], tick)
        self.director.run_step(self.store, key, tick, self.budget, self.generator, self.dry_run,
                               window=window, context=context)

    def run(self):
        for priority, prefix in enumerate(('@schedule/', '@evaluate/')):
            for path, key in self.store.scan_prefix(prefix):
                minute = int(path.split('/')[1])
                if minute > self.end:
                    break
                self.push(minute, priority, key)
        while self.queue:
            tick = self.queue[0][0]
            ready = {}
            while self.queue and self.queue[0][0] == tick:
                _, priority, _, key = heapq.heappop(self.queue)
                if priority == 0:
                    self.task(key, tick)
                    continue
                candidate = self.store.get('director/' + key)
                if not candidate or candidate['resolved'] or candidate['next_eval_minute'] > tick:
                    continue  # replaced wakeup, not a second activation
                wake = queue_key(candidate['next_eval_minute'], key)
                if self.store.get(wake) is None:
                    continue
                if candidate['requires_player_decision']:
                    self.reason = self.reason or candidate['reason']
                    self.store.delete(wake)
                    self.store.delete(f"@watch/{candidate['subgraph_root_id']}/{key}")
                    self.store.put('director/' + key, {**candidate, 'resolved': True})
                else:
                    ready[key] = candidate
            if self.reason:
                self.end = tick
                break
            for key, candidate in sorted(ready.items(), key=lambda pair: (-pair[1]['total_score'], pair[0])):
                if self.skip:
                    self.pool[key] = WindowCandidate.observe(self.pool.get(key), candidate, tick)
                else:
                    self.beat(key, tick)
        for window in sorted(self.pool.values(), key=lambda c: (-c.peak_score, -c.final_score, c.candidate_id)):
            self.beat(window.candidate_id, self.end, window)


class InterruptedDraft(dict):
    """Only the planner may include already-effective scene changes at a breakpoint."""


class SimulationPipeline:
    MACRO_SKIP_THRESHOLD = 7 * 1440

    def plan(self, view, turn, node_id, *, generator=None, dry_run=True, agent_version=None):
        from macro import MacroFieldEngine
        request = view.rules.turn.model_validate(turn)
        store = Overlay(None, view.store, view.root)
        start, player = view.now, view.hot['controlled_id']
        target = start + request.minutes
        if 'advance' in request.model_fields_set:
            # Independent pulses never consume native tasks or director candidates.
            return store, deepcopy(turn), {'status': 'dry_run_ok' if dry_run else 'committed',
                'actual_end_time': start, 'target_time': start, 'reason': None, 'executed': [], 'director': {}}
        if target >= 10**18:
            raise ValueError('超出模拟时间范围')
        edits = request.simulation or SimulationEdits()
        exchange = None
        if agent_version is not None:
            exchange = AgentExchange(agent_version, request.input, target, edits.director_replies)
        elif edits.director_replies:
            raise ValueError('导演答复需要与客户端预演相同的版本')
        stop = target
        interruption = None
        if view.hot.get('evolution'):
            from domains.evolution import native
            forecast = native(deepcopy(view.hot['evolution']), request.minutes)
            if forecast['interrupted']:
                stop, interruption = forecast['actual_until'], forecast['reason']
        window = _Window(store, start, stop, node_id, player, generator, dry_run, exchange)
        window.run()
        if window.end == stop and interruption:
            window.reason = interruption
        if exchange:
            exchange.finish(window.budget, dry_run)
        end = window.end
        if window.reason:
            # Nothing supplied for the requested endpoint is true at the breakpoint yet.
            draft = InterruptedDraft(input=request.input, narration=window.reason, minutes=end - start)
            if request.start_clock is not None:
                draft['start_clock'] = request.start_clock
        else:
            draft = deepcopy(turn)
            draft.pop('simulation', None)
            if view.hot.get('evolution'):
                # The closed graph cannot prove independence of a native backfill.
                # Permit historical annotations, never new projections or recomputation.
                for event in edits.events:
                    at = event.get('valid_time', end)
                    if type(at) is not int or at < end and (event.get('event_type') != 'note'
                            or event.get('projections_spec') or event.get('causal_parents')):
                        raise ValueError('无法证明历史补录不影响已结算事实，请从影响发生前分叉')
                for field in edits.fields:
                    at = field.get('valid_from', end)
                    if type(at) is not int or at < end:
                        raise ValueError('不能追溯修改已结算区间的宏观场，请从更早节点分叉')
            macro = MacroFieldEngine()
            for key, spec in edits.field_types.items():
                macro.declare(store, key, spec)
            for interval in edits.fields:
                macro.add(store, {'valid_from': end, 'valid_to': None, **interval})
            for target_id, profile in edits.profiles.items():
                store.put('profiles/' + target_id, profile.model_dump())
                entity_context(store, target_id, end)
            if edits.director_config:
                store.put('simulation/config', edits.director_config.model_dump())
            for event in edits.events:
                window.event(event, end)
            _check_schedule(store, edits.schedule, node_id)
            for scheduled in edits.schedule:
                _schedule(store, scheduled.model_dump(), end)
        for room, menu in window.menu.items():
            scene = draft.setdefault('changes', {}).setdefault('scenes', {}).setdefault(room, {})
            current = scene.get('menu', {})
            if current is None or any(k in current and current[k] != v for k, v in menu.items()):
                raise ValueError('手动菜单与已生效上新冲突')
            scene['menu'] = {**menu, **current}
        from constraints import ConstraintEngine
        for room, changes in draft.get('changes', {}).get('scenes', {}).items():
            if 'menu' not in changes:
                continue
            target_id = 'scene:' + room
            facts = [dict(target_id=target_id, kind='HARD', granularity='point', valid_from=end,
                          predicate='menu', op='contains', value=name) for name in changes['menu'] or {}]
            if changes['menu'] is None:
                for record in ConstraintEngine.resolve_effective_constraints(store, target_id):
                    if record['predicate'] in ('menu', 'menu_contains'):
                        facts.append(dict(target_id=target_id, kind='HARD', granularity='point', valid_from=end,
                                          predicate='menu', op='not_contains', value=record['value']))
            ConstraintEngine.validate_retroactive_admission(store, facts)
        report = {'status': 'interrupted' if window.reason else ('dry_run_ok' if dry_run else 'committed'),
                  'actual_end_time': end, 'target_time': target, 'reason': window.reason,
                  'executed': window.executed, 'director': window.budget}
        return store, draft, report

    def execute_turn(self, branch_name, target_time, timeline, generator=None, dry_run=False, *, turn=None,
                     agent_version=None, review=None, recorder=None):
        import timeline as tree
        from worldgraph import WorldGraph
        db = timeline
        position = tree.position(db, branch_name)
        head = position[1]
        view = tree.reader(db, head)
        if target_time is not None and (type(target_time) is not int or target_time < view.now):
            raise ValueError('目标时间无效')
        if turn is None:
            if target_time is None:
                raise ValueError('需要目标时间或完整回合')
            turn = {'minutes': target_time - view.now, 'input': '等待', 'narration': '时间流逝。'}
        if target_time is not None and turn.get('minutes') != target_time - view.now:
            raise ValueError('目标时间与回合时长不符')
        if not dry_run and generator is not None and db.in_transaction:
            raise ValueError('外部生成器不能在写事务内运行')
        # SQLite node IDs are slot-wide. A fork's head+1 may already be another branch.
        next_id = db.execute('SELECT max(id)+1 FROM nodes').fetchone()[0]
        store, draft, report = self.plan(view, turn, next_id, generator=generator, dry_run=dry_run,
                                         agent_version=agent_version)
        if dry_run:
            from action_projection import project_causal
            settled = WorldGraph._from_validated(view.full()).commit(draft, recorder=recorder)
            from runtime.game import rehearsal
            rehearsal(view, settled._facts)
            project_causal(store, settled._facts, next_id)
            return {**report, 'preview': draft}
        owns_transaction = not db.in_transaction
        if owns_transaction:
            db.execute('BEGIN IMMEDIATE')
        db.execute('SAVEPOINT simulation_turn')
        try:
            if (tree.position(db, branch_name) != position or
                    db.execute('SELECT max(id)+1 FROM nodes').fetchone()[0] != next_id):
                raise ValueError('分支或存档已变化，请重新预演')
            chain = tree._chain(db, head)
            node = tree._play(db, draft, branch_name, head, view.hot, len(chain) > 1, store,
                              review=review, report=report, recorder=recorder)
            if node != next_id:
                raise ValueError('节点编号冲突')
            root = tree.reader(db, node).root
            db.execute('RELEASE simulation_turn')
        except BaseException:
            db.execute('ROLLBACK TO simulation_turn')
            db.execute('RELEASE simulation_turn')
            if owns_transaction:
                db.rollback()
            raise
        if owns_transaction:
            db.commit()
        return {**report, 'node': node, 'root': root}
