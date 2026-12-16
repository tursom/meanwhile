"""Indexed director wakeups. A beat may publish facts, never player actions or state edits."""

from dataclasses import asdict, dataclass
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
    from simulation import _native
    candidate = DirectorCandidate.model_validate(thaw(spec)).model_dump()
    path = 'director/' + candidate['candidate_id']
    _native(overlay, 'register', private={path: thaw(overlay.get(path))}, candidate=candidate, minute=valid_time)


def refresh_watched(store, edits, minute):
    """Only inspect subscriptions on actually changed custom nodes, including rule deltas."""
    from simulation import _Window, _native
    nodes = {path: thaw(node) for path, node in edits.items() if path.startswith('graph/nodes/')}
    if nodes:
        _native(store, 'watch', adapter=_Window(store), nodes=nodes, minute=minute)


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
        from simulation import _native
        result = _native(None, 'observe', previous=asdict(previous) if previous else None,
                         candidate=thaw(candidate), minute=tick)
        return cls(**result['window'])


class AgentExchange:
    """Recompute the same bounded assignments on preview and commit, without a job table."""

    def __init__(self, version, player_input, target_time, replies):
        self.scope = (version, player_input, target_time)
        self.replies = dict(replies)
        self.pending = []
        self.reserved = {}

    @staticmethod
    def identity(scope, payload):
        candidate = payload['candidate']
        identity = [*scope, candidate['candidate_id'], payload['time'], payload['window']]
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:32]

    def request(self, payload, day):
        task_id = self.identity(self.scope, payload)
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
        from simulation import _Window, _native
        exchange = self.exchange
        version, player_input, target = exchange.scope if exchange else (None, '', tick_time)
        adapter = _Window(turn_overlay, None, generator, version, player_input)
        adapter.target = target
        result = _native(turn_overlay, 'beat', adapter=adapter, node=self.node_id, id=candidate_id,
                         time=tick_time, config=self.config.model_dump(), dry_run=dry_run,
                         generator=generator is not None, controlled_id=self.controlled_id,
                         window=asdict(window) if window else None, context=context or {}, agent_version=version,
                         used=budget_state.get('beats_attempted', 0), reserved=exchange.reserved if exchange else {},
                         pending=exchange.pending if exchange else [],
                         simulation={'director_replies': exchange.replies if exchange else {}})
        if exchange:
            exchange.replies = result['replies']
            exchange.pending = result['pending']
            exchange.reserved = {int(k): v for k, v in result['reserved'].items()}
        budget_state['beats_attempted'] = result['used']
        for outcome, ids in result['outcomes'].items():
            budget_state.setdefault(outcome, []).extend(ids)
        return 'accepted' in result['outcomes']
