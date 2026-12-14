"""Build story.rules/2 packs from trusted Python functions at compile time.

Use ordinary loops for static data, ctx.when(...) for runtime conditions,
and ctx.min/ctx.max instead of Python's ordering-based min/max.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path

import rule_ir

__all__ = ['RuleSet', 'Character', 'Scene', 'Event', 'Node', 'Edge', 'Component']


class Event(Enum):
    TimeElapsed = 'time_elapsed'


class Character:
    """Selection type for ctx.select(Character)."""


class Scene:
    """Destination type for person.follow('core.LocatedIn', Scene)."""


@dataclass(frozen=True)
class Node:
    """Custom graph node type for ctx.select(Node('graph.Crystal'))."""
    type: str


@dataclass(frozen=True)
class Edge:
    """Custom graph edge type for ctx.select(Edge('graph.Charge'))."""
    type: str


@dataclass(frozen=True)
class Component:
    """Component type for ctx.select(Component('magic.Caster')).prop('mana')."""
    type: str


_SELECTORS = {Node: 'node', Edge: 'edge', Component: 'component'}
_ACTIVE = ContextVar('active_rule', default=None)


class _Symbol:
    __slots__ = ('_ctx',)

    def __bool__(self):
        raise TypeError('symbolic values have no Python truth value; use ctx.when, &, | and ~')


class _Ref(_Symbol):
    __slots__ = ('_path',)

    def __init__(self, ctx, path):
        self._ctx = ctx
        self._path = path

    def __getattr__(self, name):
        self._ctx._check_active()
        path = f'{self._path}.{name}'
        if path in rule_ir.READS:
            return _Expr(self._ctx, {'get': path})
        raise AttributeError(f'unknown field: {path}')

    def prop(self, path):
        self._ctx._check_active()
        if self._path != 'person':
            raise ValueError('only Character has native property paths')
        return _NativeTarget(self._ctx, {'get': 'person.' + rule_ir.native_path(path)})

    def follow(self, relation, target):
        self._ctx._check_active()
        if self._path != 'person' or relation != 'core.LocatedIn' or target is not Scene:
            raise ValueError("only Character.follow('core.LocatedIn', Scene) is supported")
        return _Ref(self._ctx, 'room')


class _GraphRef(_Symbol):
    __slots__ = ()

    def __init__(self, ctx):
        self._ctx = ctx

    def prop(self, name):
        self._ctx._check_active()
        key = rule_ir.property_key(name, component=self._ctx._selected['kind'] == 'component')
        return _Target(self._ctx, {'get': 'properties.' + key})


def _binary(op, reverse=False):
    def build(self, other):
        left, right = (other, self) if reverse else (self, other)
        return self._ctx._op(op, left, right)
    return build


class _Expr(_Symbol):
    __slots__ = ('_node',)

    def __init__(self, ctx, node):
        self._ctx = ctx
        self._node = node

    __add__ = _binary('add')
    __radd__ = _binary('add', reverse=True)
    __sub__ = _binary('sub')
    __rsub__ = _binary('sub', reverse=True)
    __mul__ = _binary('mul')
    __rmul__ = _binary('mul', reverse=True)
    __eq__ = _binary('eq')
    __ne__ = _binary('ne')
    __gt__ = _binary('gt')
    __lt__ = _binary('lt')
    __ge__ = _binary('ge')
    __le__ = _binary('le')
    __and__ = _binary('and')
    __rand__ = _binary('and', reverse=True)
    __or__ = _binary('or')
    __ror__ = _binary('or', reverse=True)
    min = _binary('min')
    max = _binary('max')

    def __neg__(self):
        return self._ctx._op('sub', 0, self)

    def __invert__(self):
        return self._ctx._op('not', self)


class _Target(_Expr):
    __slots__ = ()

    def adjust(self, amount):
        ctx = self._ctx
        value = ctx._value(amount)
        ctx._effects.append({'op': 'adjust', 'field': self._node['get'].split('.', 1)[1],
                             'when': ctx._condition, 'value': value})

    increase = adjust

    def decrease(self, amount):
        self.adjust(self._ctx._op('sub', 0, amount))


class _NativeTarget(_Target):
    __slots__ = ()

    @property
    def capacity(self):
        self._ctx._check_active()
        return _Expr(self._ctx, {'get': self._node['get'] + '.capacity'})


class _Context:
    def __init__(self):
        self._effects = []
        self._condition = True
        self._selected = None

    def _check_active(self):
        if _ACTIVE.get() is not self:
            raise ValueError('symbol used outside its rule context')

    def _value(self, value):
        self._check_active()
        if isinstance(value, _Expr):
            if value._ctx is not self:
                raise ValueError('expression from another rule context')
            return value._node
        if type(value) in (int, bool, str):
            return value
        raise TypeError('expected a symbolic expression or an int, bool or str literal')

    def _op(self, op, *args):
        return _Expr(self, {'op': op, 'args': [self._value(arg) for arg in args]})

    @property
    def minutes(self):
        self._check_active()
        return _Expr(self, {'get': 'event.minutes'})

    def min(self, left, right):
        return self._op('min', left, right)

    def max(self, left, right):
        return self._op('max', left, right)

    def select(self, entity):
        self._check_active()
        if entity is Character:
            selection = rule_ir.CHARACTER
        elif type(entity) in _SELECTORS:
            selection = rule_ir.graph_selector(_SELECTORS[type(entity)], entity.type)
        else:
            raise ValueError('expected Character, Node(type), Edge(type) or Component(type)')
        if self._selected is not None and self._selected != selection:
            raise ValueError('only one selection per rule is supported')
        self._selected = selection
        return _Ref(self, 'person') if entity is Character else _GraphRef(self)

    @contextmanager
    def when(self, condition):
        current = self._value(condition)
        previous = self._condition
        if previous is not True:
            current = {'op': 'and', 'args': [previous, current]}
        self._condition = current
        try:
            yield
        finally:
            self._condition = previous

    def _build(self, rule_id, event, fn):
        token = _ACTIVE.set(self)
        try:
            fn(self)
        finally:
            _ACTIVE.reset(token)
        if not self._selected:
            raise ValueError(f'{rule_id}: missing ctx.select(...)')
        return {'id': rule_id, 'on': event.value, 'select': self._selected, 'effects': self._effects}


class RuleSet:
    """Register rules in declaration order; each compile builds a fresh pack."""

    def __init__(self, id, version, requires=None):
        self._id = rule_ir.identifier(id)
        self._version = version
        self._requires = {} if requires is None else deepcopy(requires)
        self._rules = {}

    def on(self, event, id=None):
        """Use the function name as the rule id unless explicitly overridden."""
        if event is not Event.TimeElapsed:
            raise ValueError('expected Event.TimeElapsed')

        def register(fn):
            name = fn.__name__ if id is None else id
            rule_ir.identifier(name)
            if name in self._rules:
                raise ValueError(f'duplicate rule id: {name}')
            self._rules[name] = (event, fn)
            return fn

        return register

    def compile(self, path=None):
        """Validate before creating any output. Only the validated IR is written."""
        rules = [_Context()._build(name, event, fn)
                 for name, (event, fn) in self._rules.items()]
        raw = {'ir': rule_ir.IR, 'id': self._id, 'version': self._version,
               'requires': deepcopy(self._requires), 'rules': rules}
        pack = rule_ir.validate_pack(raw)
        if path is not None:
            output = Path(path)
            text = json.dumps(pack, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            data = (text + '\n').encode('utf-8')
            if len(data) > rule_ir.MAX_BYTES:
                raise ValueError('compiled rule pack exceeds the IR file size limit')
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
        return pack
