"""Indexed director wakeups. A beat may publish facts, never player actions or state edits."""

from dataclasses import asdict, dataclass, replace
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from overlay import thaw


Id = Annotated[str, Field(pattern=r'^[A-Za-z0-9_:.\-]{1,128}$')]
Minute = Annotated[int, Field(ge=0, lt=10**18)]
Score = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', allow_inf_nan=False)


class DirectorConfig(Strict):
    max_beats_per_day: int = Field(default=2, ge=0, le=32)
    max_beats_per_commit: int = Field(default=3, ge=0, le=32)
    failure_cooldown_minutes: int = Field(default=1440, gt=0, le=10**9)


class DirectorCandidate(Strict):
    type: Literal['director_candidate'] = 'director_candidate'
    candidate_id: Id
    subgraph_root_id: Id
    role: Literal['daily', 'causal', 'dramatic'] = 'daily'
    next_eval_minute: Minute
    cooldown_until: Minute = 0
    salience_components: dict[Id, Score] = Field(default_factory=dict, max_length=16)
    total_score: Score | None = None
    requires_player_decision: bool = False
    reason: str = Field(default='需要玩家决定', min_length=1, max_length=256)
    resolved: bool = False
    watch_field: Id | None = None
    beat: dict[str, JsonValue] | None = None


def queue_key(minute, key):
    return f'@evaluate/{minute:018}/{key}'


def register_candidate(overlay, spec, valid_time):
    candidate = DirectorCandidate.model_validate(thaw(spec)).model_dump()
    key = candidate['candidate_id']
    previous = overlay.get('director/' + key)
    if previous:
        overlay.delete(queue_key(previous['next_eval_minute'], key))
        overlay.delete(f"@watch/{previous['subgraph_root_id']}/{key}")
        candidate['cooldown_until'] = max(previous['cooldown_until'], candidate['cooldown_until'])
    if candidate['watch_field'] and not candidate['subgraph_root_id'].startswith('node:'):
        raise ValueError('watch_field 仅支持自定义节点百分比属性')
    values = candidate['salience_components'].values()
    if candidate['total_score'] is None:
        candidate['total_score'] = sum(values) / max(len(values), 1)
    when = max(valid_time, candidate['cooldown_until'], candidate['next_eval_minute'])
    candidate['next_eval_minute'] = when
    overlay.put('director/' + key, candidate)
    if not candidate['resolved']:
        overlay.put(queue_key(when, key), key)
        if candidate['watch_field']:
            overlay.put(f"@watch/{candidate['subgraph_root_id']}/{key}", key)


def refresh_watched(store, edits, minute):
    """Only inspect subscriptions on actually changed custom nodes, including rule deltas."""
    for path, node in edits.items():
        if not path.startswith('graph/nodes/'):
            continue
        root = 'node:' + path.removeprefix('graph/nodes/')
        prior = store.get(path) or {}
        for _, key in list(store.scan_prefix(f'@watch/{root}/')):
            candidate = thaw(store.get('director/' + key))
            name = candidate['watch_field']
            value = (node or {}).get('properties', {}).get(name)
            if value is None:
                candidate['resolved'] = True
            elif value == prior.get('properties', {}).get(name):
                continue
            elif type(value) is not int or not 0 <= value <= 100:
                raise ValueError('导演观察值必须是 0 至 100 的整数')
            else:
                candidate['salience_components']['pressure'] = value / 100
                candidate['total_score'] = None
                candidate['next_eval_minute'] = minute
            register_candidate(store, candidate, minute)


@dataclass(frozen=True)
class WindowCandidate:
    candidate_id: str
    first_eligible_at: int
    peak_at: int
    peak_score: float
    final_score: float
    activation_count: int
    resolved_at: int | None = None
    requires_player_decision: bool = False

    @classmethod
    def observe(cls, previous, candidate, tick):
        score = candidate['total_score']
        if previous is None:
            return cls(candidate['candidate_id'], tick, tick, score, score, 1,
                       requires_player_decision=candidate['requires_player_decision'])
        return replace(previous, peak_at=tick if score > previous.peak_score else previous.peak_at,
                       peak_score=max(score, previous.peak_score), final_score=score,
                       activation_count=previous.activation_count + 1, resolved_at=None)


class AgentExchange:
    """Recompute the same bounded assignments on preview and commit, without a job table."""

    def __init__(self, version, player_input, target_time, replies):
        self.scope = (version, player_input, target_time)
        self.replies = dict(replies)
        self.pending = []
        self.reserved = {}

    def request(self, payload, day):
        candidate = payload['candidate']
        identity = [*self.scope, candidate['candidate_id'], payload['time'], payload['window']]
        task_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:32]
        if task_id in self.replies:
            return True, self.replies.pop(task_id)
        self.pending.append({'task_id': task_id, **payload})
        self.reserved[day] = self.reserved.get(day, 0) + 1
        return False, None

    def finish(self, budget, dry_run):
        if self.replies:
            raise ValueError('导演答复与本回合任务不匹配，请重新预演')
        if self.pending:
            if dry_run:
                budget['requests'] = self.pending
            else:
                budget['deferred'] = [task['candidate']['candidate_id'] for task in self.pending]


class GhostDirector:
    def __init__(self, node_id=0, controlled_id=None, config=None, exchange=None):
        self.node_id = node_id
        self.controlled_id = controlled_id
        self.config = config or DirectorConfig()
        self.exchange = exchange

    def run_step(self, turn_overlay, candidate_id, tick_time, budget_state, generator,
                 dry_run=False, *, window=None, context=None):
        from causality import EventProjector
        key = 'director/' + candidate_id
        candidate = turn_overlay.get(key)
        if (not candidate or candidate['cooldown_until'] > tick_time or candidate['requires_player_decision']
                or candidate['next_eval_minute'] > tick_time and window is None):
            return False
        if candidate['resolved'] and window is None:
            return False
        config = self.config
        # Aggregates charge the day of peak relevance, not all against the last day.
        day = (window.peak_at if window else tick_time) // 1440
        daily = f'director_budget/{day}'
        attempts = turn_overlay.get(daily) or 0
        used = budget_state.setdefault('beats_attempted', 0)
        exchange = self.exchange
        reserved = len(exchange.pending) if exchange else 0
        daily_reserved = exchange.reserved.get(day, 0) if exchange else 0
        if used + reserved >= config.max_beats_per_commit or attempts + daily_reserved >= config.max_beats_per_day:
            return False
        payload = {'candidate': thaw(candidate), 'time': tick_time, 'context': context or {},
                   'window': asdict(window) if window else None, 'controlled_id': self.controlled_id}
        from_agent = exchange is not None and candidate['beat'] is None
        if from_agent:
            answered, proposal = exchange.request(payload, day)
            if not answered:
                return False  # A missing reply is not a failed generation or a paid attempt.
        budget_state['beats_attempted'] += 1
        turn_overlay.put(daily, attempts + 1)
        child = turn_overlay.fork_child()
        try:
            if not from_agent and (generator is None or dry_run):
                proposal = thaw(candidate['beat'])
            elif not from_agent:
                try:
                    proposal = getattr(generator, 'generate_beat', generator)(payload)
                except Exception as exc:
                    raise ValueError('导演生成失败') from exc
            if not isinstance(proposal, dict) or set(proposal) != {'events'}:
                raise ValueError('导演只能提出因果事件')
            events = proposal['events']
            if not isinstance(events, list) or not 1 <= len(events) <= 8:
                raise ValueError('导演事件数无效')
            for event in events:
                if not isinstance(event, dict):
                    raise ValueError('导演事件无效')
                event = {'valid_time': tick_time, 'event_type': 'director_beat', **event}
                if event['event_type'] == 'menu_update':
                    raise ValueError('菜单变化必须由确定性事件声明')
                actors = event.get('actor_ids', [])
                if self.controlled_id and ({self.controlled_id, 'character:' + self.controlled_id} & set(actors)):
                    raise ValueError('导演不能代替玩家行动')
                if not (window.first_eligible_at if window else tick_time) <= event['valid_time'] <= tick_time:
                    raise ValueError('导演事件越过窗口')
                for spec in event.get('projections_spec', []):
                    if not isinstance(spec, dict) or spec.get('type') not in ('constraint', 'close_persistent', 'belief'):
                        raise ValueError('导演投影类型不允许')
                    target = spec.get('subject', spec.get('target_id'))
                    if spec['type'] == 'close_persistent':
                        record = child.get('constraints/' + spec['target_constraint_id'])
                        target = record['target_id'] if record else None
                    if self.controlled_id and target in (
                            self.controlled_id, 'character:' + self.controlled_id):
                        raise ValueError('导演不能决定玩家状态')
                EventProjector().project(child, event, self.node_id)
        except (ValueError, TypeError, KeyError):
            # Failed proposals never leak partial facts, indexes or actions.
            failed = thaw(candidate)
            failed['cooldown_until'] = tick_time + config.failure_cooldown_minutes
            register_candidate(turn_overlay, failed, tick_time)
            outcome = 'skipped' if from_agent and proposal is None else 'discarded'
            budget_state.setdefault(outcome, []).append(candidate_id)
            return False
        if candidate['next_eval_minute'] <= tick_time:
            register_candidate(child, {**candidate, 'resolved': True}, tick_time)
        child.merge_into_parent()
        budget_state.setdefault('accepted', []).append(candidate_id)
        return True
