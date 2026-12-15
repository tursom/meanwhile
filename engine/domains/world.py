"""Trusted world clock, effects and lifecycle operators on native v14 facts."""

from dataclasses import dataclass, field

import casting
from contracts import TurnInput, for_registry
from domains import lifecycle, property_lifecycle
import narrative
import resource_runtime
import rewriting
from domains import rules as story_rules
import state as snapshot
from state import require
import stdlib
import views
import worldgraph


@dataclass
class Turn:
    graph: worldgraph.WorldGraph
    state: dict
    request: TurnInput
    count_turn: bool
    interrupted_draft: bool
    computed: set = field(default_factory=set)
    effects: list = field(default_factory=list)
    recorder: object | None = None
    actions: rewriting.Plan = field(init=False)
    identities: dict = field(init=False)

    @property
    def previous(self):
        return self.graph._facts

    def writes(self):
        writes = {}
        for owner, name in self.computed:
            writes.setdefault(owner, set()).add(name)
        for effect in self.effects:
            writes.setdefault(effect['actor'], set()).add(effect['field'])
        return writes


def pulse(turn):
    from domains import evolution
    state = turn.state
    require(bool(state['evolution']), '本世界未配置独立演化域')
    state['turn'] = evolution.play(state, turn.request)
    if 'resources' in state:
        state['resources']['events'] = []


def endpoint(turn):
    """Resolve interruption before *any* endpoint input or duration is used."""
    state, request = turn.state, turn.request
    report = None
    if state['evolution']:
        from domains import evolution
        report = evolution.native(state['evolution'], request.minutes)
        if report['interrupted'] and not turn.interrupted_draft:
            draft = {'input': request.input, 'minutes': report['actual_until'] - report['from'],
                     'narration': report['reason']}
            if request.start_clock is not None:
                draft['start_clock'] = request.start_clock
            turn.request = request = for_registry(turn.previous['definitions']).turn.model_validate(draft)
    state['tracking']['turn'] += int(turn.count_turn)
    state['turn'] = {'payments': [], 'changes': {}, 'routes': {}, 'schedule': [],
                     **request.model_dump(mode='json', exclude_unset=True)}
    if report is not None:
        state['turn']['evolution_report'] = report
    for who, edit in request.changes.get('characters', {}).items():
        require(who in state['characters'], '人物未登记')
        invalid = edit.keys() - state['characters'][who].keys()
        require(not invalid, f'{who} 未挂载对应能力：{sorted(invalid)}')


def elapsed(turn):
    state, request = turn.state, turn.request
    world = state['world']
    deadline = lifecycle.Clock(state['tracking']['turn'], world['elapsed_minutes'] + request.minutes)
    property_lifecycle.expire(state, deadline)
    turn.effects = story_rules.settle(state, request.minutes, request.changes.get('characters', {}),
                                      recorder=turn.recorder)
    turn.computed.update(worldgraph.settle(turn.graph, state, request.minutes))
    for effect in turn.effects:
        owner, name = effect['actor'], effect['field']
        if owner.startswith(('node:', 'edge:')):
            kind, key = owner.split(':')
            require((owner, name) not in turn.computed and key not in getattr(request.graph, kind + 's')
                    and name not in request.graph.property_edits.get(owner, {}),
                    f'{owner}.{name} 已由规则包结算，不能重复修改')
    snapshot.tick(world, request.minutes, request.start_clock)


def resources(turn):
    state, effects = turn.state, turn.effects
    timed = stdlib.settle_time(state, turn.request.minutes, effects)
    turn.computed.update(timed)
    start = len(effects)
    resource_runtime.settle(state, state['turn'].get('invoke', []), effects, timed=timed)
    # A resource component edit can invalidate derived flags (e.g. overflow).
    # Reconcile only then, without advancing the interval a second time.
    if any(row['actor'].startswith('character:') for row in effects[start:]):
        turn.computed.update(stdlib.settle_time(state, 0))


def statuses(turn):
    if 'author' in turn.state:
        import authoring
        turn.computed.update(authoring.settle(turn.previous, turn.state, turn.request.status_values,
                                              recorder=turn.recorder))
    else:
        require(not turn.request.status_values, '本线没有可编辑的创世状态')
    turn.actions.guard()


def render(turn):
    narrative.settle(turn.state, views.blocks_for_turn(turn.state, turn.request))


def arrivals(turn):
    state = turn.state
    if state.get('resources', {}).get('waiting') or 'arrivals' in state['turn']:
        casting.arrive(state, state['turn'].get('arrivals', []))


def validate(state, *, local=False):
    return worldgraph.WorldGraph._from_validated(snapshot._validated(state, local=local))


def collect(turn, *, local):
    state = snapshot._validated(turn.state, local=local, writes=turn.writes())
    lifecycle.update(turn.previous, state, turn.request)
    # Expiration must never hide invalid graph edits. Reuse this index if the
    # sweep did not remove anything; only a changed graph needs rebuilding.
    result = worldgraph.WorldGraph._from_validated(state)
    report = lifecycle.collect(state, previous=turn.previous, request=turn.request, plan=turn.actions)
    require(turn.actions.balance == rewriting.protected(state), '回收不能丢失受管存量')
    if report['removed']:
        result = validate(state, local=local)
    return result, report
