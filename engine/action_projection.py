"""Project settled receipts. No action execution, balance access or storage writes."""

from hashlib import sha256
import re
from typing import Literal

from pydantic import Field, TypeAdapter, field_validator

from action_contract import Strict
from causality import EventProjector, ImmutableFactConflict
from constraints import ConstraintEngine
from overlay import Overlay
from type_system.registry import Alias, Qualified
from worldgraph import Event, Text


class Belief(Strict):
    subject: Alias
    proposition: Text
    confidence: float = Field(default=1.0, ge=0, le=1, allow_inf_nan=False)
    attitude: Text = 'believes'


class Constraint(Strict):
    target: Alias
    kind: Literal['HARD', 'SOFT', 'NEGATIVE'] = 'HARD'
    granularity: Literal['point', 'persistent'] = 'point'
    predicate: Text
    op: Text = 'eq'
    value: bool | Text

    def spec(self, ref):
        return dict(type='constraint', target_id=ref, **self.model_dump(exclude={'target'}))


class Causal(Strict):
    actors: list[Alias] = Field(default_factory=list, max_length=16)
    targets: list[Alias] = Field(default_factory=list, max_length=16)
    beliefs: list[Belief] = Field(default_factory=list, max_length=16)
    constraints: list[Constraint] = Field(default_factory=list, max_length=16)


class Projection(Strict):
    event: Event | None = None
    causal: Causal | None = None

    @field_validator('causal', mode='before')
    @classmethod
    def reference_only(cls, value):
        if value is True:
            return Causal()
        if value == {}:
            raise ValueError('只引用结果请用 causal: true')
        return value


_DECLARATIONS = TypeAdapter(dict[Qualified, Projection])
_RESERVED = re.compile(r'outcome_[a-f0-9]{40}')


def _check_keys(events):
    if any(_RESERVED.fullmatch(key) for key in events):
        raise ValueError('不能手写、修改或删除变换结果的记忆')


def validate(state):
    """Link every declaration to all transforms producing that receipt type."""
    import composition
    import domain_actions
    import spatial_actions

    if state['step'] == 0:
        _check_keys(state['graph']['events'])
    library = state['rewrites']
    native = composition.actions | spatial_actions.actions | domain_actions.actions
    producers = {'economy.Paid': [{'actor': 'core.Character', 'recipient': 'core.Character'}]}
    for transform in library['transforms'].values():
        producers.setdefault(transform['record']['type'], []).append(transform['roles'])
    for kind, projection in _DECLARATIONS.validate_python(library['projections']).items():
        people, refs = set(), set()
        if event := projection.event:
            people.update(event.participants + event.witnesses)
            if not people:
                raise ValueError(f'{kind} 记忆需要参与者或目击者')
        if causal := projection.causal:
            if any(len(group) != len(set(group)) for group in (causal.actors, causal.targets)):
                raise ValueError(f'{kind} 因果角色重复')
            refs.update(causal.actors + causal.targets)
            people.update(b.subject for b in causal.beliefs)
            refs.update(c.target for c in causal.constraints)
            ConstraintEngine.validate_retroactive_admission(Overlay(), [
                dict(c.spec(c.target), valid_from=0) for c in causal.constraints])
        elif projection.event is None:
            raise ValueError(f'{kind} 缺少投影')
        # Native actions can have variable roles. Bind those against the actual receipt.
        if kind not in producers and kind not in native:
            raise ValueError(f'{kind} 没有对应的变换结果')
        for roles in producers.get(kind, ()):
            if not refs <= roles.keys() or any(roles.get(r) != 'core.Character' for r in people):
                raise ValueError(f'{kind} 投影角色未声明或人物角色类型不符')


def _receipts(state):
    declarations = state['rewrites']['projections']
    if not declarations:
        return
    turn = state['turn']
    end = state['world']['elapsed_minutes']
    seen = set()
    for outcome in turn.get('outcomes', ()):
        request_id = outcome['id']
        if request_id in seen or not end - turn['minutes'] <= outcome['at'] <= end:
            raise ValueError('变换结果 ID 重复或不在实际结算时段')
        seen.add(request_id)
        if outcome['type'] not in declarations:
            continue
        # Memories expose their key. Never use the request ID, type or a role verbatim.
        digest = sha256(f"{state['step']}:{request_id}".encode()).hexdigest()[:40]
        yield digest, outcome, Projection.model_validate(declarations[outcome['type']])


def _person(state, roles, role):
    ref = roles.get(role, '')
    who = ref.removeprefix('character:')
    if who == ref or who not in state['characters']:
        raise ValueError('投影角色未绑定有效人物')
    return who


def project(state):
    """Publish a complete memory batch only on the isolated post-settlement snapshot."""
    _check_keys(state['turn'].get('graph', {}).get('events', {}))
    events = state['graph']['events']
    additions = {}
    for digest, outcome, projection in _receipts(state):
        if not (event := projection.event):
            continue
        people = {r: _person(state, outcome['roles'], r) for r in event.participants + event.witnesses}
        # Two different roles can bind the same person. Recheck the actual audience.
        data = Event(summary=event.summary, participants=[people[r] for r in event.participants],
                     witnesses=[people[r] for r in event.witnesses],
                     perspectives={people[r]: s for r, s in event.perspectives.items()}).model_dump()
        key = 'outcome_' + digest
        if key in events and events[key] != data:
            raise ImmutableFactConflict('变换结果记忆冲突')
        additions[key] = data
    events.update(additions)


def project_causal(store, state, node_id):
    """Stage causal facts on the same overlay as the window, before CAS publication."""
    child = None
    index = 0
    for digest, outcome, projection in _receipts(state):
        if not (causal := projection.causal):
            continue
        if store is None:
            raise ValueError('因果投影需要本轮模拟事务')
        if child is None:
            child = store.fork_child()
        roles = outcome['roles']
        specs = [dict(type='belief', **b.model_dump(exclude={'subject'}, exclude_unset=True),
                      subject='character:' + _person(state, roles, b.subject)) for b in causal.beliefs]
        specs.extend(c.spec(roles.get(c.target)) for c in causal.constraints)
        # BeliefEngine uses lexical source order to break ties within one minute/node.
        EventProjector().project_outcome(child, node_id, f'{index:08d}:{digest}', outcome,
                                         [roles.get(r) for r in causal.actors],
                                         [roles.get(r) for r in causal.targets], specs)
        index += 1
    if child is not None:
        child.merge_into_parent()
