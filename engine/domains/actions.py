"""Trusted action handlers for a subject's private response window."""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Action:
    """Prepare resolves local references; only settle may consult the world."""
    prepare: Callable
    settle: Callable


def node(ref, graph, bindings, kinds):
    from runtime.subjective_patch import check, target, visible

    kind, key = target(ref, bindings)
    check(kind == 'node' and visible(graph, key) and graph['nodes'][key]['kind'] in kinds)
    return key


HOLD = 'inventory.Hold'
HOLD_FEEDBACK = {'empty': '伸手摸了摸口袋，没摸到要找的东西。', 'held': '东西已经拿在手里。',
                 'miss': '没能拿出东西。'}


def _prepare_hold(attempt, graph, bindings):
    from runtime.subjective_patch import check, fields

    fields(attempt, ['operation', 'arguments'])
    args = attempt['arguments']
    fields(args, ['item', 'hand'])
    check(args['hand'] in ('left', 'right'))
    key = node(args['item'], graph, bindings, ('subjective.Entity',))
    check(graph['nodes'][key].get('affordance') == HOLD)
    args['item'] = key


def _settle_hold(state, anchor, task, attempt, action_id, command, arbitrate, resolve_item):
    import clothing
    from observation import sense_level
    from runtime.bindings import INDEX, key
    from runtime.subjective_patch import check, root

    who, gen = task['scope'], task['gen']
    base = root(who, gen)
    args = attempt['arguments']

    def feedback(code):
        command['feedback'][base] = code

    if f'character:{who}/hands' in command.get('activity', {}).get('locks', {}):
        return feedback('miss')
    actor = state['characters'][who]
    if not {'inventory.Carrier', 'anatomy.Hands'} <= set(actor['capabilities']) or actor['hands'].get(args['hand']):
        return feedback('miss')
    table = anchor.get(key(who, gen))
    item = None
    if table is None:
        if resolve_item is not None and anchor.get(INDEX) is None:  # Legacy stories only.
            item = resolve_item(anchor.root, who, gen, args['item'])
            check(item is None or type(item) is str)
    else:
        links = table.get(args['item'], {})
        candidates = [ref for ref in links if ref.startswith('item:')]
        # Do not disambiguate a belief by probing the actor's real inventory.
        if len(candidates) == 1:
            ref, = candidates
            if state['generations'].get(ref) == links[ref] and ref[5:] in state['items']:
                item = ref[5:]
    if item not in actor['inventory']:
        return feedback('empty' if sense_level(state, who, 'touch') == 'open' else 'miss')
    if clothing.wearing(actor, item) or item in actor['hands'].values():
        return feedback('miss')
    feedback('held')
    return dict(id=action_id, type=HOLD, params=dict(hand=args['hand']),
                roles=dict(actor='character:' + who, item='item:' + item))


hold = Action(_prepare_hold, _settle_hold)
