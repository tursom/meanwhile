"""Link bounded transform formulas and dispatch their numeric work to Rust."""

import json
import unicodedata

from pydantic import Field

from action_contract import Strict
from compiler.expressions import formula_syntax
from type_system.registry import Alias


class Calculation(Strict):
    name: Alias
    expr: str = Field(min_length=1, max_length=512)


class Guard(Strict):
    check: str = Field(min_length=1, max_length=512)


class Formula(Strict):
    formula: str = Field(min_length=1, max_length=512)


_NUMBER = 'number'


def _kind(node, depth=0):
    if depth > 24:
        raise ValueError('公式嵌套过深')
    if not isinstance(node, dict):
        return bool if type(node) is bool else _NUMBER
    if 'field' in node:
        return _NUMBER
    op = node['op']
    types = [_kind(a, depth + 1) for a in node['args']]
    logical = op in ('and', 'or', 'not')
    expected = [bool, _NUMBER, _NUMBER] if op == 'choose' else [bool if logical else _NUMBER] * len(types)
    if types != expected:
        raise ValueError('公式的布尔与数值操作数不匹配')
    return bool if logical or op in ('lt', 'lte', 'gt', 'gte', 'eq') else _NUMBER


def _input(value):
    if type(value) is int and -(2**63) <= value < 2**63:
        return value
    if type(value) is str and len(value) <= 40:
        if value.isascii():
            return value
        # Decimal strings accept Unicode decimal digits and surrounding whitespace.
        return ''.join(str(unicodedata.decimal(c, c)) for c in value.strip())
    raise ValueError('公式输入超出范围')


def _native(**request):
    from meanwhile_native import formula
    try:
        return json.loads(formula(json.dumps(request, allow_nan=False, separators=(',', ':'))))
    except ValueError as exc:
        # Conversion and capture traps historically escape the expression handler.
        import decimal
        signal = str(exc)
        if signal in ('ConversionSyntax', 'InvalidOperation', 'Overflow', 'Underflow'):
            error = getattr(decimal, signal)
            raise (decimal.InvalidOperation if signal == 'ConversionSyntax' else error)([error]) from exc
        raise


class Program:
    def __init__(self, steps, inputs):
        self.inputs = set(inputs)
        self.names = self.inputs | {'pi'}
        if self.inputs & {'pi', 'current', 'true', 'false', 'not', 'and', 'or'}:
            raise ValueError('公式参数使用保留名')
        self.steps = []
        self.writes = {}
        for step in steps:
            if isinstance(step, Guard):
                self.steps.append((None, self._parse(step.check, bool)))
            else:
                if step.name in self.names or step.name in ('current', 'true', 'false', 'not', 'and', 'or'):
                    raise ValueError('公式变量重复或使用保留名')
                self.steps.append((step.name, self._parse(step.expr, _NUMBER)))
                self.names.add(step.name)

    def _parse(self, source, kind, *, write=False):
        tree = formula_syntax(source, self.names | {'current'} if write else self.names)
        if _kind(tree) != kind:
            raise ValueError('公式结果类型不匹配')
        return tree

    def bind(self, source):
        self.writes[source] = self._parse(source, _NUMBER, write=True)

    def run(self, params, captured):
        result = _native(steps=self.steps, values={k: _input(params[k]) for k in self.inputs})
        self.values = result['values']  # Exact wire values, independent of capture precision.
        for name, _ in self.steps:
            if name is not None:
                captured[name] = result['captured'][name]

    def write(self, source, current):
        return _native(write=self.writes[source], values=self.values, current=_input(current))
