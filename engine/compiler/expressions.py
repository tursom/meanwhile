"""Bounded v8 source expressions and exact reference arithmetic for verified IR."""

from fractions import Fraction
import math
import operator
import re

from . import canonical, errors as err


_MAX_SOURCE = 4096
_MAX_TOKENS = 512
_MAX_NESTING = 40
# An operation adds both an object and an args array to the enclosing plan.
_MAX_OP_DEPTH = (canonical.MAX_DEPTH - 10) // 2
_LOCAL = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,63}')
_TOKEN = re.compile(r'[ \t\n\r]+|\$?[A-Za-z][A-Za-z0-9_]*|[0-9]+|<=|>=|==|!=|[-+*/(),<>]')
_BINARY = {
    'or': (1, 'or'), 'and': (2, 'and'),
    '<': (4, 'lt'), '<=': (4, 'lte'), '>': (4, 'gt'), '>=': (4, 'gte'),
    '==': (4, 'eq'), '!=': (4, 'eq'),
    '+': (5, 'add'), '-': (5, 'sub'), '*': (6, 'mul'), '/': (6, 'div'),
}
_ARITY = {'floor': 1, 'ceil': 1, 'min': 2, 'max': 2, 'clamp': 3, 'delta_since': 2}
_BOOL = {'true': True, 'false': False, 'True': True, 'False': False}
_LOGICAL = ('and', 'or', 'not')
_COMPARISONS = ('lt', 'lte', 'gt', 'gte', 'eq')


def _fail(path, code, message):
    raise err.VerifierError(err.Diagnostic('parse', path, code, message))


def _literal(value, path):
    if type(value) is bool or (type(value) is int and -canonical.MAX_INT - 1 <= value <= canonical.MAX_INT):
        return value
    _fail(path, err.E_INVALID_SCHEMA, 'expected boolean or signed 64-bit integer')


def _tokens(source, path):
    if len(source) > _MAX_SOURCE:
        _fail(path, err.E_BUDGET_EXCEEDED, 'expression too long')
    pos = 0
    result = []
    while pos < len(source):
        match = _TOKEN.match(source, pos)
        if not match:
            if source[pos] in '.:' and result and _LOCAL.fullmatch(result[-1]):
                _fail(path, err.E_CROSS_SCOPE_DIRECT_REF, 'references must be local')
            _fail(path, err.E_INVALID_SCHEMA, f'invalid token at offset {pos}')
        pos = match.end()
        if not match[0].isspace():
            result.append(match[0])
            if len(result) > _MAX_TOKENS:
                _fail(path, err.E_BUDGET_EXCEEDED, 'too many expression tokens')
    return iter(result)


class _Parser:
    arity = _ARITY

    def __init__(self, source, slots, metrics, params, path):
        self.slots, self.metrics, self.params = slots, metrics, params
        self.path = path
        self.tokens = _tokens(source, path)
        self.current = next(self.tokens, '')

    def take(self, expected=None):
        token = self.current
        if not token or (expected and token != expected):
            _fail(self.path, err.E_INVALID_SCHEMA, f'expected {expected or "expression"}')
        self.current = next(self.tokens, '')
        return token

    def reference(self, name):
        if name in self.slots and name in self.metrics:
            _fail(self.path, err.E_AMBIGUOUS_SYMBOL, f'ambiguous reference: {name}')
        if name in self.slots:
            key, local = 'field', self.slots[name]
        elif name in self.metrics:
            key, local = 'metric', self.metrics[name]
        else:
            _fail(self.path, err.E_UNRESOLVED_SYMBOL, f'unknown reference: {name}')
        if type(local) is str and any(c in local for c in '/:.'):
            _fail(self.path, err.E_CROSS_SCOPE_DIRECT_REF, 'references must be local')
        if type(local) is not str or not _LOCAL.fullmatch(local):
            _fail(self.path, err.E_INVALID_SCHEMA, 'invalid local ID')
        return {key: local}

    def call(self, name, depth):
        if name not in self.arity:
            _fail(self.path, err.E_INVALID_SCHEMA, 'unknown expression operation')
        self.take('(')
        args = []
        for i in range(self.arity[name]):
            if i:
                self.take(',')
            args.append(self.expression(depth + 1))
        self.take(')')
        if name == 'delta_since':
            axis, anchor = args
            if not (type(axis) is dict and 'metric' in axis and type(anchor) is dict and 'field' in anchor):
                _fail(self.path, err.E_TYPE_MISMATCH, 'expected metric axis and field anchor')
            return {'op': name, 'axis': axis['metric'], 'anchor': anchor['field']}
        return {'op': name, 'args': args}

    def atom(self, depth, minimum):
        token = self.take()
        if token == '(':
            node = self.expression(depth + 1)
            self.take(')')
            return node
        if token == 'not' and minimum <= 3:
            return {'op': 'not', 'args': [self.expression(depth + 1, 3)]}
        if token == '-' and not self.current.isdigit():
            return {'op': 'sub', 'args': [0, self.expression(depth + 1, 7)]}
        if token == '-' or token.isdigit():
            digits = self.take() if token == '-' else token
            if len(digits) > 19 or (digits.startswith('0') and (len(digits) > 1 or token == '-')):
                _fail(self.path, err.E_INVALID_SCHEMA, 'invalid integer literal')
            return _literal(int(digits) * (-1 if token == '-' else 1), self.path)
        if token in _BOOL:
            return _BOOL[token]
        if token.startswith('$'):
            name = token[1:]
            if name not in self.params:
                _fail(self.path, err.E_UNRESOLVED_SYMBOL, f'unknown parameter: {name}')
            return _literal(self.params[name], self.path)
        if not token[0].isalpha() or token in _LOGICAL:
            _fail(self.path, err.E_INVALID_SCHEMA, 'expected operand')
        if self.current == '(':
            return self.call(token, depth)
        return self.reference(token)

    def expression(self, depth=0, minimum=1):
        if depth > _MAX_NESTING:
            _fail(self.path, err.E_BUDGET_EXCEEDED, 'expression nesting limit')
        left = self.atom(depth, minimum)
        compared = False
        while self.current in _BINARY:
            precedence, op = _BINARY[self.current]
            if precedence < minimum:
                break
            if op in _COMPARISONS:
                if compared:
                    _fail(self.path, err.E_INVALID_SCHEMA, 'use explicit boolean combinations')
                compared = True
            token = self.take()
            right = self.expression(depth + 1, precedence + 1)
            left = {'op': op, 'args': [left, right]}
            if token == '!=':
                left = {'op': 'not', 'args': [left]}
        return left


def _check(node, path, depth=0, *, fields=None):
    """Check lowered depth and static types, leaving range proofs to the IR verifier."""
    if depth > _MAX_OP_DEPTH:
        _fail(path, err.E_BUDGET_EXCEEDED, 'expression tree depth limit')
    if type(node) is not dict:
        return type(node)
    if 'field' in node:
        if fields is None:
            return None
        kind = fields[node['field']]['kind']
        if kind not in ('Boolean', 'Integer'):
            _fail(path, err.E_TYPE_MISMATCH, 'expected scalar field')
        return bool if kind == 'Boolean' else int
    if 'args' not in node:
        return int
    op, args = node['op'], node['args']
    types = [_check(arg, path, depth + 1, fields=fields) for arg in args]
    expected = bool if op in _LOGICAL or (op == 'eq' and bool in types) else int
    if any(t not in (None, expected) for t in types):
        _fail(path, err.E_TYPE_MISMATCH, 'incompatible operands')
    if op == 'clamp' and not (type(args[1]) is int and type(args[2]) is int and
                              (fields is not None or args[1] <= args[2])):
        _fail(path, err.E_TYPE_MISMATCH, 'invalid clamp range')
    if op == 'div' and fields is None:
        divisor = args[1]
        if type(divisor) is dict and 'field' in divisor:
            return int  # The verifier checks the field's declared minimum.
        if type(divisor) is dict and divisor.get('op') == 'clamp':
            divisor = divisor['args'][1]
        if type(divisor) is not int or divisor <= 0:
            _fail(path, err.E_TYPE_MISMATCH, 'divisor not proven positive')
    return bool if op in _LOGICAL or op in _COMPARISONS else int


def _syntax(source, *, slots, metrics, params, path, parser_type=_Parser):
    if any(type(table) is not dict for table in (slots, metrics, params)):
        _fail(path, err.E_INVALID_SCHEMA, 'expected symbol tables')
    if type(source) is not str:
        return _literal(source, path)
    parser = parser_type(source, slots, metrics, params, path)
    node = parser.expression()
    if parser.current:
        _fail(path, err.E_INVALID_SCHEMA, 'unexpected trailing token')
    return node


class _FormulaParser(_Parser):
    arity = {'sqrt': 1, 'abs': 1, 'sin': 1, 'cos': 1, 'exp': 1, 'ln': 1,
             'floor': 1, 'ceil': 1, 'round': 1, 'min': 2, 'max': 2, 'choose': 3}


def formula_syntax(source, names):
    """Share the bounded lexer/parser only. This is not v8 IR."""
    return _syntax(source, slots={key: key for key in names}, metrics={}, params={},
                   path='/formula', parser_type=_FormulaParser)


def parse(source: str | int | bool, *, slots: dict[str, str], metrics: dict[str, str],
          params: dict, path: str = '') -> dict | int | bool:
    """Lower source names and scalar parameter values without interpreting host syntax."""
    node = _syntax(source, slots=slots, metrics=metrics, params=params, path=path)
    _check(node, path)
    return node


_OPS = {
    'add': operator.add, 'sub': operator.sub, 'mul': operator.mul, 'div': Fraction,
    'floor': math.floor, 'ceil': math.ceil, 'min': min, 'max': max,
    'clamp': lambda x, lo, hi: min(max(x, lo), hi),
    'lt': operator.lt, 'lte': operator.le, 'gt': operator.gt, 'gte': operator.ge, 'eq': operator.eq,
    'and': operator.and_, 'or': operator.or_, 'not': operator.not_,
}


def evaluate(expr, values: dict) -> int | bool | Fraction:
    """Evaluate verified IR against a flat local-ID snapshot, with no implicit rounding."""
    def fail(message, code=err.E_TYPE_MISMATCH):
        raise err.VerifierError(err.Diagnostic('evaluate', '', code, message))

    def read(key):
        if key not in values:
            fail(f'missing local value: {key}', err.E_UNRESOLVED_SYMBOL)
        value = values[key]
        if type(value) not in (int, bool, Fraction) or not -canonical.MAX_INT - 1 <= value <= canonical.MAX_INT:
            fail('expected exact scalar')
        return value

    def visit(node):
        if type(node) in (int, bool):
            return node
        if 'field' in node:
            return read(node['field'])
        if 'metric' in node:
            return read(node['metric'])
        op = node['op']
        if op == 'delta_since':
            now, anchor = read(node['axis']), read(node['anchor'])
            if type(now) is not int or type(anchor) is not int or not 0 <= anchor <= now:
                fail('invalid elapsed axis or anchor')
            return now - anchor
        args = [visit(arg) for arg in node['args']]
        logical = op in _LOGICAL or (op == 'eq' and type(args[0]) is bool)
        if any((type(arg) is bool) != logical for arg in args):
            fail('incompatible operands')
        if op == 'div' and args[1] <= 0:
            fail('expected positive divisor')
        result = _OPS[op](*args)
        if not -canonical.MAX_INT - 1 <= result <= canonical.MAX_INT:
            fail('arithmetic overflow')
        return result

    if type(values) is not dict:
        fail('expected local value map', err.E_INVALID_SCHEMA)
    return visit(expr)
