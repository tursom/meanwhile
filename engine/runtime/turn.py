"""One host-owned execution plan per authorized v14 world turn.

The caller supplies a closed graph and owns publication (or discards the
result for preview). Neither the draft nor a story can select operators.
"""

from copy import deepcopy

from contracts import for_registry
from domains import world, world_actions
from simulation import InterruptedDraft
from worldgraph import _changed


# Independent pulses share admission and rendering, not the native clock,
# expiry, action queue or turn counter.
_PULSE = (world.pulse, world.render)
_NATIVE = (
    world.endpoint,
    world.elapsed,
    world_actions.dispatch,
    world_actions.apply_edits,
    world.resources,
    world_actions.bind,
    world_actions.project,
    world.statuses,
    world.render,
    world.arrivals,
)


def execute(graph, mutation, *, local=False, count_turn=True, recorder=None):
    """Return a new validated graph. Never publish or retry a partial plan."""
    previous = graph._facts
    request = for_registry(previous['definitions']).turn.model_validate(mutation)
    if 'simulation' in request.model_fields_set:
        raise ValueError('模拟变更须通过时间线提交或预演')
    pulse = 'advance' in request.model_fields_set
    plan = _PULSE if pulse else _NATIVE
    # One private workspace. The previous receipt is replaced, not replayed.
    state = deepcopy({**previous, 'turn': {}})
    state['step'] += 1
    turn = world.Turn(graph, state, request, count_turn, isinstance(mutation, InterruptedDraft), recorder=recorder)
    for operator in plan:
        operator(turn)
        if recorder is not None:
            recorder.settled(operator.__name__, turn)

    # Validation and collection are barriers, never a second execution.
    if pulse:
        result, report = world.validate(state), {}
    else:
        result, report = world.collect(turn, local=local)
    result.gc_report = report
    result.rule_effects = turn.effects
    result.dirty = frozenset(_changed(previous, result._facts))
    return result
