"""Evaluate compiled local contributions on one frozen input frame. No host writes."""
from collections import defaultdict

from compiler import expressions
from compiler.adjustments import Adjustment, Block
from . import reducers


def _run(block: Block, frame, check):
    # Temporaries are overwritten in definition order; only inputs survive a block.
    for index, expr in enumerate(block.steps):
        unknown = False
        for arg in expr['args']:
            if isinstance(arg, dict) and check(frame[arg['field']]) is None:
                unknown = True
        frame[f't{index}'] = None if unknown else check(expressions.evaluate(expr, frame))
    result = block.result
    return check(frame[result['field']]) if isinstance(result, dict) else result


def contributions(program: tuple[Adjustment, ...], inputs: dict, *, check):
    """Only guards and targets are eager. No output feeds back into another effect."""
    frame = inputs.copy()
    grouped = defaultdict(list)
    for effect in program:
        if frame[effect.target] is None or _run(effect.guard, frame, check) is not True:
            continue
        value = _run(effect.delta, frame, check)
        if value is not None:
            grouped[effect.target].append(value)
    return {slot: check(reducers.reduce_values('sum', amounts)) for slot, amounts in grouped.items()}
