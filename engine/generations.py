"""Branch-local incarnation numbers. Missing live records are never resolved from tombstones."""

from collections.abc import Mapping


def identities(state):
    """Compare identities in the same loaded slice; scalar/property changes preserve identity."""
    yield 'world', None
    for group in ('characters', 'items', 'scenes', 'passages', 'relationships'):
        for key in state[group]:
            yield f'{group[:-1]}:{key}', None
    for key, room in state['scenes'].items():
        for fixture in room.get('facilities') or {}:
            yield f'facility:{key}:{fixture}', None
    graph = state['graph']
    for key, obj in graph['nodes'].items():
        yield 'node:' + key, obj['type']
    for key, obj in graph['edges'].items():
        yield 'edge:' + key, (obj['type'], obj['source'], obj['target'])
    for key in graph['events']:
        yield 'event:' + key, None


def advance(state, before: Mapping):
    """Called after a structural edit, including each structural action in a queue."""
    counters = state['generations']
    for ref, identity in identities(state):
        if ref not in before or identity != before[ref]:
            counters[ref] = counters.get(ref, 0) + 1


def bind(state, action):
    expected = action.get('expected_generations', {})
    roles = action['roles']
    if expected.keys() - roles.keys():
        raise ValueError('预期代次包含未绑定角色')
    counters = state['generations']
    bound = {}
    for role, ref in roles.items():
        # Attach creates its part. Its previous incarnation, if any, is no longer live.
        if ref == 'external' or (action['type'] == 'composition.Attach' and role == 'part'):
            if role in expected:
                raise ValueError(f'{role} 不能指定预期代次')
            continue
        number = counters.get(ref)
        if number is None or expected.get(role, number) != number:
            raise ValueError(f'角色 {role} 的实例不存在或代次不符：{ref}')
        bound[role] = number
    return bound


def validate(state):
    counters = state['generations']
    for ref, _ in identities(state):
        if state['step'] == 0:
            counters.setdefault(ref, 1)
        elif ref not in counters:
            raise ValueError(f'缺少实例代次：{ref}')
    for result in state['turn']['outcomes']:
        roles = result['roles']
        expected = {key for key, ref in roles.items() if ref != 'external'}
        if result['generations'].keys() != expected or any(
                n > counters.get(roles[key], 0) for key, n in result['generations'].items()):
            raise ValueError('动作结果的实例代次无效')
