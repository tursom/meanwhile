"""Resolve component members statically and emit the standard v2 blueprint AST."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .parser import BUILTINS, PRECEDENCE, Parser
from .syntax import Document, Expr, Member, Token


@dataclass(frozen=True)
class Scope:
    # Only immutable slots/literals may be substituted across action statements.
    bindings: dict[str, str] | None = None
    present: frozenset[tuple[str, str]] = frozenset()
    permission: str | None = None
    calls: tuple[str, ...] = ()


def _first_read(expr: Expr, owner: str, fields: dict) -> bool:
    """A leading read of self's stored field already fails on a missing component."""
    while expr.kind in ('binary', 'unary', 'call') and expr.args and not expr.keys:
        expr = expr.args[0]
    component, _, field = expr.name.rpartition('.')
    return (expr.kind == 'field' and component == owner and field in fields
            and expr.args[0].kind == 'var' and expr.args[0].name == 'self')


class Lower:
    def __init__(self, parser: Parser):
        self.doc = parser.doc
        self.members = parser.members
        self.helpers = {}
        self.checked = set()
        self.remaining = 200_000
        self.output = 8 << 20

    def charge(self, t: Token, size=0):
        self.remaining -= 1
        self.output -= size
        if self.remaining < 0 or self.output < 0:
            raise t.error('member expansion exceeds blueprint budget')

    def helper(self, name: str, t: Token, params: dict, expr: str):
        # The native expression compiler type checks and inlines predicates, even
        # non-boolean ones. Numeric parameter names preserve declaration order
        # across its ordered maps. None of these helpers is a public action.
        self.helpers[name] = dict(params=params, expr=expr)
        self.doc.locations[f'predicates.{name}'] = t

    def declare_members(self):
        for section in ('predicates', 'capabilities'):
            for name in self.doc.get(section, {}):
                if name.startswith('__mw_') or name in BUILTINS | {'get', 'has'}:
                    raise self.doc.locate(f'{section}.{name}').error(f'reserved function name {name}')
        # A new, unrelated declaration must not renumber existing call targets.
        # Prefix the owner length to distinguish (A_B, C) from (A, B_C).
        self.symbols = {key: f'__mw_{len(m.component)}_{key.replace(".", "_")}'
                        for key, m in self.members.items()}
        self.checked_by_read = set()
        for key, m in self.members.items():
            comp = self.doc.get('components', {}).get(m.component)
            if not comp:
                raise m.token.error(f'unknown local component {m.component}')
            fields = comp.get('fields', {})
            name = key.split('.')[1]
            if name in fields:
                first = self.doc.locate(f'components.{m.component}.fields.{name}')
                raise m.token.error(f'member {key} conflicts with field at {first.line}:{first.col}')
            if m.kind != 'action' and _first_read(m.spec['expr'], m.component, fields):
                self.checked_by_read.add(key)

        for key, m in self.members.items():
            symbol = self.symbols[key]
            receiver = f'ref({self.doc["components"][m.component]["target"]})'
            formal = {'self': receiver, **m.params}
            bindings = {k: f'p{i:05}' for i, k in enumerate(formal)}
            params = {bindings[k]: ty for k, ty in formal.items()}
            this = bindings['self']
            if m.kind == 'action':
                # This guard both checks the full call signature and enforces
                # receiver presence against the authorized transaction view.
                self.helper(symbol, m.token, params, f'has({this}, {m.component})')
            else:
                scope = Scope(bindings, frozenset({(this, m.component)}))
                result = self.render(m.spec['expr'], scope)
                # An identity predicate checks the declared return type in Rust.
                check_type = '__mw_result' + symbol
                self.helper(check_type, m.token, {'value': m.spec['returns']}, 'value')
                self.helper(symbol, m.token, params, f'{check_type}({result})')

    def variable(self, e: Expr, scope: Scope) -> str:
        if scope.bindings is None:
            return e.name
        if e.name not in scope.bindings:
            raise e.token.error(f'unbound member variable {e.name}')
        value = scope.bindings[e.name]
        self.charge(e.token, len(value))
        return value

    def assume(self, expr: Expr, scope: Scope) -> Scope:
        # Only a successful test on a stable slot proves presence. Never carry
        # these facts across effects or into the graph operator's own frame.
        if expr.kind == 'binary' and expr.name == 'and':
            return self.assume(expr.args[1], self.assume(expr.args[0], scope))
        if expr.kind == 'has' and expr.args[0].kind == 'var':
            ref = self.variable(expr.args[0], scope)
            return replace(scope, present=scope.present | {(ref, expr.name)})
        return scope

    def resolve(self, expr: Expr, kind: str) -> Member:
        m = self.members.get(expr.name)
        if not m or m.kind != kind:
            actual = m.kind if m else 'unknown member'
            raise expr.token.error(f'expected {kind} for {expr.name}, got {actual}')
        if len(m.params) != len(expr.args) - 1:
            raise expr.token.error(f'{expr.name} expects {len(m.params)} arguments')
        return m

    def render(self, e: Expr, scope: Scope, minimum=0) -> str:
        self.charge(e.token)
        name = e.name
        if e.kind == 'literal':
            return name
        if e.kind == 'var':
            return self.variable(e, scope)
        if e.kind == 'binary':
            prec = PRECEDENCE[name]
            left, right = e.args
            first = self.render(left, scope, prec + (prec == 4))
            rhs = self.assume(left, scope) if name == 'and' else scope
            text = f'{first} {name} {self.render(right, rhs, prec + 1)}'
            return f'({text})' if prec < minimum else text
        if e.kind == 'unary':
            prec = 3 if name == 'not' else 7
            text = ('not ' if name == 'not' else '-') + self.render(e.args[0], scope, prec)
            return f'({text})' if prec < minimum else text
        if e.kind in ('has', 'lacks'):
            text = f'has({self.render(e.args[0], scope)}, {name})'
            if e.kind == 'lacks':
                return f'(not {text})' if minimum > 3 else f'not {text}'
            return text
        if e.kind == 'call':
            if name.rsplit('.', 1)[-1].startswith('__mw_') or name in ('has', 'get'):
                raise e.token.error(f'not a source function: {name}')
            if name in self.doc.get('predicates', {}):
                params = self.doc['predicates'][name]['params']
                if len(e.args) != len(params) or set(e.keys) != set(params):
                    raise e.token.error(f'{name} expects named arguments: {", ".join(params)}')
            elif name in BUILTINS or name in self.doc.get('capabilities', {}):
                if e.keys:
                    raise e.token.error(f'{name} expects positional arguments')
            elif '.' not in name:
                raise e.token.error(f'unknown local function {name}; qualify dependency names with ::')
            else:
                self.doc.external_calls.append((e.token, name, e.keys, len(e.args)))
            args = e.args
            if e.keys:
                args = [arg for _, arg in sorted(zip(e.keys, args))]
            return f'{name}({", ".join(self.render(arg, scope) for arg in args)})'
        if e.kind == 'field' and name not in self.members:
            return f'get({self.render(e.args[0], scope)}, {name})'
        if e.kind in ('field', 'method'):
            m = self.resolve(e, 'property' if e.kind == 'field' else 'fn')
            args = [self.render(arg, scope) for arg in e.args]
            if name not in self.checked_by_read and (args[0], m.component) not in scope.present:
                raise e.token.error(f'guard the receiver with has {m.component} before reading {name}')
            return f'{self.symbols[name]}({", ".join(args)})'
        raise e.token.error('expected a component field, property or function')

    def value(self, value, path: str, scope: Scope):
        if isinstance(value, Expr):
            self.doc.locations[path] = value.token
            text = self.render(value, scope)
            self.charge(value.token, len(text))
            return text
        if isinstance(value, dict):
            return {k: self.value(v, f'{path}.{k}', scope) for k, v in value.items()}
        if isinstance(value, list):
            return [self.value(v, f'{path}.{i}', scope) for i, v in enumerate(value)]
        return value

    def inline(self, call: Expr, scope: Scope, path: str, out: list):
        m = self.resolve(call, 'action')
        if scope.permission != m.spec['required_perm']:
            raise call.token.error('call requires an enclosing action with the same permission')
        if call.name in scope.calls or len(scope.calls) >= 32:
            raise call.token.error(f'recursive or excessively deep call to {call.name}')
        # A field read could change between two statements. No action-local
        # capture slots exist in blueprint/2, so only stable operands are safe.
        if any(arg.kind not in ('var', 'literal') for arg in call.args):
            raise call.token.error('call requires stable arguments (parameters or literals)')
        args = [self.render(arg, scope) for arg in call.args]
        if any(a in ('node', 'edge', 'acc', 'self', 'start', 'end', 'checkpoint') for a in args):
            raise call.token.error('call cannot capture an implicit loop binding')
        check = f'{self.symbols[call.name]}({", ".join(args)})'
        self.charge(call.token, len(check))
        self.doc.locations[f'{path}.{len(out)}'] = call.token
        out.append(dict(op='guard', expr=check))
        bindings = dict(zip(('self', *m.params), args, strict=True))
        inner = Scope(bindings, scope.present | {(args[0], m.component)}, scope.permission,
                      (*scope.calls, call.name))
        for guard in m.spec.get('guards', []):
            p = f'{path}.{len(out)}'
            self.doc.locations[p] = guard.token
            out.append(dict(op='guard', expr=self.value(guard, p + '.expr', inner)))
            inner = self.assume(guard, inner)
        self.body(m.spec['body'], path, inner, out)
        self.checked.add(call.name)

    def body(self, body: list, path: str, scope: Scope, out: list):
        for t, stmt in body:
            self.charge(t)
            op = stmt['op']
            if op == 'call':
                self.inline(stmt['call'], scope, path, out)
                scope = replace(scope, present=frozenset())
                continue
            p = f'{path}.{len(out)}'
            self.doc.locations[p] = t
            if 'component' in stmt:
                fields = stmt['fields'] if op == 'patch' else [stmt['field']]
                for field in fields:
                    key = stmt['component'] + '.' + field
                    if key in self.members:
                        raise t.error(f'{key} is not a writable field')
            result = {}
            for key, val in stmt.items():
                if key == 'body':
                    result[key] = []
                    bindings = scope.bindings
                    if bindings is not None:
                        locals_ = ('node',) if op == 'for_each' else ('start', 'end', 'checkpoint')
                        bindings = {**bindings, **{k: k for k in locals_}}
                    inner = replace(scope, bindings=bindings, present=frozenset())
                    self.body(val, p + '.body', inner, result[key])
                else:
                    context = Scope() if key == 'graph' else scope
                    if op == 'project' and key == 'fields' and 'where' in stmt:
                        context = self.assume(stmt['where'], scope)
                    result[key] = self.value(val, p + '.' + key, context)
            out.append(result)
            scope = (self.assume(stmt['expr'], scope) if op == 'guard'
                     else replace(scope, present=frozenset()))

    def lower(self) -> Document:
        self.declare_members()
        for section in ('capabilities', 'predicates', 'indexes', 'actions', 'queries', 'views', 'reactions'):
            specs = self.doc.get(section, {})
            for key, spec in (enumerate(specs) if isinstance(specs, list) else specs.items()):
                path = f'{section}.{key}'
                scope = Scope(permission=spec.get('required_perm'))
                for k in ('expr', 'where'):
                    if k in spec:
                        spec[k] = self.value(spec[k], path + '.' + k, scope)
                for i, guard in enumerate(spec.get('guards', [])):
                    spec['guards'][i] = self.value(guard, f'{path}.guards.{i}', scope)
                    scope = self.assume(guard, scope)
                if 'body' in spec:
                    body = spec['body']
                    spec['body'] = []
                    self.body(body, path + '.body', scope, spec['body'])
        # Uncalled actions would otherwise escape Rust type checking. Keep their
        # validation bodies off the wire and out of all public action tables.
        for key, m in self.members.items():
            if m.kind == 'action' and key not in self.checked:
                symbol = self.symbols[key]
                while symbol in self.doc.get('actions', {}):
                    symbol += '_'
                self.doc.locations[f'actions.{symbol}'] = m.token
                body = []
                args = tuple(Expr(m.token, 'var', k) for k in ('__mw_receiver', *m.params))
                permission = m.spec['required_perm']
                self.inline(Expr(m.token, 'method', key, args), Scope(permission=permission),
                            f'actions.{symbol}.body', body)
                receiver = self.doc['components'][m.component]['target']
                params = {'__mw_receiver': f'ref({receiver})', **m.params}
                self.doc.validation_actions[symbol] = dict(params=params, required_perm=permission, body=body)
        if self.helpers:
            self.doc.setdefault('predicates', {}).update(self.helpers)
        return self.doc
