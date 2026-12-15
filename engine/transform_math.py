"""Bounded scalar measurements for graph transforms; no graph lookup or host evaluation."""

from decimal import Context, Decimal, DecimalException, ROUND_CEILING, ROUND_FLOOR, Underflow, localcontext
import operator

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


PI = Decimal('3.1415926535897932384626433832795028841971693993751')
_CONTEXT = Context(prec=40, Emin=-96, Emax=96)
_CONTEXT.traps[Underflow] = True


def _trig(x, cosine):
    # Reduce before summation. Fixed work and decimal rounding keep replays independent of libm.
    if abs(x) > 10**12:
        raise ValueError('三角函数角度超出范围')
    x = x.remainder_near(2 * PI)
    term = total = Decimal(1) if cosine else x
    for i in range(1 if cosine else 2, 80, 2):
        term = -term * x * x / (i * (i + 1))
        total += term
        if abs(term) < Decimal('1e-44'):
            break
    return total


_OPS = {
    'add': operator.add, 'sub': operator.sub, 'mul': operator.mul, 'div': operator.truediv,
    'sqrt': Decimal.sqrt, 'ln': Decimal.ln, 'exp': Decimal.exp, 'abs': abs,
    'sin': lambda v: _trig(v, False), 'cos': lambda v: _trig(v, True),
    'floor': lambda v: v.to_integral_value(rounding=ROUND_FLOOR),
    'ceil': lambda v: v.to_integral_value(rounding=ROUND_CEILING), 'round': Decimal.to_integral_value,
    'min': min, 'max': max, 'lt': operator.lt, 'lte': operator.le, 'gt': operator.gt,
    'gte': operator.ge, 'eq': operator.eq, 'not': operator.not_,
}


def _kind(node, depth=0):
    if depth > 24:
        raise ValueError('公式嵌套过深')
    if not isinstance(node, dict):
        return bool if type(node) is bool else Decimal
    if 'field' in node:
        return Decimal
    op = node['op']
    types = [_kind(a, depth + 1) for a in node['args']]
    logical = op in ('and', 'or', 'not')
    expected = [bool, Decimal, Decimal] if op == 'choose' else [bool if logical else Decimal] * len(types)
    if types != expected:
        raise ValueError('公式的布尔与数值操作数不匹配')
    return bool if logical or op in ('lt', 'lte', 'gt', 'gte', 'eq') else Decimal


def _eval(node, values):
    if not isinstance(node, dict):
        return node if type(node) is bool else Decimal(node)
    if 'field' in node:
        return values[node['field']]
    op, args = node['op'], node['args']
    if op == 'choose':
        return _eval(args[1] if _eval(args[0], values) else args[2], values)
    if op == 'and':
        return _eval(args[0], values) and _eval(args[1], values)
    if op == 'or':
        return _eval(args[0], values) or _eval(args[1], values)
    result = _OPS[op](*(_eval(arg, values) for arg in args))
    if isinstance(result, Decimal) and not result.is_finite():
        raise ValueError('公式未得到有限数')
    return result


def _number(value):
    if type(value) is int and -(2**63) <= value < 2**63 or type(value) is str and len(value) <= 40:
        return Decimal(value)
    raise ValueError('公式输入超出范围')


def _evaluate(tree, values):
    try:
        with localcontext(_CONTEXT):
            return _eval(tree, values)
    except DecimalException as exc:
        raise ValueError('公式运算超界或无定义') from exc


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
                self.steps.append((step.name, self._parse(step.expr, Decimal)))
                self.names.add(step.name)

    def _parse(self, source, kind, *, write=False):
        tree = formula_syntax(source, self.names | {'current'} if write else self.names)
        if _kind(tree) != kind:
            raise ValueError('公式结果类型不匹配')
        return tree

    def bind(self, source):
        self.writes[source] = self._parse(source, Decimal, write=True)

    def run(self, params, captured):
        self.values = {key: _number(params[key]) for key in self.inputs}
        self.values['pi'] = PI
        for name, tree in self.steps:
            result = _evaluate(tree, self.values)
            if name is None:
                if not result:
                    raise ValueError('公式前置条件不成立')
            else:
                self.values[name] = result
                with localcontext(_CONTEXT) as ctx:
                    ctx.prec = 24
                    captured[name] = format(result.normalize(), 'f') if result else '0'

    def write(self, source, current):
        value = _evaluate(self.writes[source], self.values | {'current': _number(current)})
        if value != value.to_integral_value() or not -(2**63) <= value < 2**63:
            raise ValueError('公式写入需要有符号 64 位整数，请显式舍入')
        return int(value)
