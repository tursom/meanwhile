"""Dispatch private attempts through the host's explicit domain registry."""

from copy import deepcopy

from .subjective_patch import check, fields


def _handler(actions, operation):
    check(type(operation) is str and operation in actions)
    return actions[operation]


def prepare(attempts, graph, bindings, *, actions, activity):
    """Replace lease handles by local references in the private window only."""
    check(type(attempts) is list and len(attempts) <= 1)
    result = deepcopy(attempts)
    for attempt in result:
        check(type(attempt) is dict and 'operation' in attempt and 'arguments' in attempt)
        operation = attempt['operation']
        if operation == 'activity.Start':
            check(activity is not None)
            activity.prepare(attempt, graph, bindings)
        elif operation == 'activity.Decide':
            fields(attempt, ['operation', 'arguments'])
            fields(attempt['arguments'], ['choice'])
            check(attempt['arguments']['choice'] in ('continue', 'stop'))
        else:
            _handler(actions, operation).prepare(attempt, graph, bindings)
    return result


def settle_attempt(state, anchor, task, attempt, action_id, command, arbitrate, resolve_item, *, actions):
    """Recheck registration at resume, before consulting any private bindings."""
    handler = _handler(actions, attempt['operation'])
    return handler.settle(state, anchor, task, attempt, action_id, command, arbitrate, resolve_item)
