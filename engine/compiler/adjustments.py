"""Lower guarded additive effects to checked, single-assignment local scalar blocks.

Only the trusted frontend supplies input slots. Blocks are ephemeral, not another
wire format. Splitting at operations gives the runtime a range/unknown boundary
at every intermediate without changing the exact expression evaluator.
"""
from dataclasses import dataclass

from . import errors, expressions


@dataclass(frozen=True)
class Block:
    steps: tuple[dict, ...]
    result: int | bool | dict


@dataclass(frozen=True)
class Adjustment:
    target: str
    guard: Block
    delta: Block


class Builder:
    """Scalar leaves are literals or local field references, never host paths."""

    def __init__(self, path):
        self.path = path
        self.steps = []
        self.fields = {}

    def input(self, slot):
        self.fields[slot] = {'kind': 'Integer'}
        return {'field': slot}

    def emit(self, op, args):
        expr = {'op': op, 'args': args}
        kind = expressions._check(expr, self.path, fields=self.fields)
        slot = f't{len(self.steps)}'
        self.steps.append(expr)
        self.fields[slot] = {'kind': 'Boolean' if kind is bool else 'Integer'}
        return {'field': slot}

    def finish(self, result, expected):
        if expressions._check(result, self.path, fields=self.fields) is not expected:
            errors.fail(self.path, errors.E_TYPE_MISMATCH, f'expected {expected.__name__}')
        return Block(tuple(self.steps), result)
