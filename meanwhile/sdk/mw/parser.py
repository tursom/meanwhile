"""Recursive descent for declarations/statements, precedence climbing for expressions.

Use wire field names from the start, but leave expressions, member calls and
statement locations intact until all forward declarations have been seen.
"""
import json

from .syntax import IDENT, Document, Expr, Member, Token, tokenize


PRECEDENCE = {'or': 1, 'and': 2, '==': 4, '!=': 4, '<': 4, '<=': 4, '>': 4,
              '>=': 4, 'has': 4, 'lacks': 4, '+': 5, '-': 5, '*': 6, '/': 6, '%': 6}
BUILTINS = {'choose', 'clamp', 'abs', 'len', 'contains', 'starts_with', 'merge_rank_rrf',
            'coalesce', 'min_non_null', 'max_non_null', 'decimal', 'rational'}
_RESERVED = {'true', 'false', 'null', 'and', 'or', 'not', 'self', 'node', 'edge', 'event', 'acc'}
_SECTIONS = {'enum': 'enums', 'component': 'components', 'facet': 'scope_facets', 'index': 'indexes',
             'predicate': 'predicates', 'capability': 'capabilities', 'hook': 'extension_points',
             'event': 'occurrences', 'query': 'queries', 'view': 'views', 'action': 'actions'}


class Parser:
    def __init__(self, source: str, filename: str):
        self.tokens = tokenize(source, filename)
        self.pos = 0
        self.doc = Document(self.here)
        self.members: dict[str, Member] = {}
        self.action_params = {}

    @property
    def here(self) -> Token:
        return self.tokens[self.pos]

    @property
    def text(self) -> str:
        return self.here.text

    def eat(self, text: str) -> bool:
        if self.text != text:
            return False
        self.pos += 1
        return True

    def expect(self, text: str):
        if not self.eat(text):
            raise self.here.error(f'expected {text!r}, got {self.text or "end of file"!r}')

    def ident(self) -> str:
        if not IDENT.fullmatch(self.text):
            raise self.here.error('expected identifier')
        if len(self.text) > 128:
            raise self.here.error('identifier exceeds 128 characters')
        name = self.text
        self.pos += 1
        return name

    def path(self) -> str:
        parts = [self.ident()]
        while self.eat('.'):
            parts.append(self.ident())
        return '.'.join(parts)

    def name(self) -> str:
        # A dot belongs to a package path only if followed by a :: qualifier.
        start = self.pos
        path = self.path()
        if self.eat('::'):
            return path + '.' + self.ident()
        self.pos = start + 1
        return self.tokens[start].text

    def uint(self, maximum: int = 2**32 - 1) -> int:
        t = self.here
        if not t.text.isdigit() or len(t.text) > 20 or int(t.text) > maximum:
            raise t.error(f'expected integer in 0..{maximum}')
        self.pos += 1
        return int(t.text)

    def integer(self) -> int:
        return -self.uint(2**63) if self.eat('-') else self.uint(2**63 - 1)

    def string(self) -> str:
        t = self.here
        if not t.text.startswith(('"', "'")):
            raise t.error('expected string')
        self.pos += 1
        raw = t.text
        if raw.startswith("'"):
            raw = '"' + raw[1:-1].replace(r"\'", "'").replace('"', r'\"') + '"'
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise t.error('invalid string') from exc

    def items(self, end: str):
        while not self.eat(end):
            yield self.here
            if self.eat(end):
                return
            self.expect(',')

    def literal(self):
        if self.eat('['):
            return [self.literal() for _ in self.items(']')]
        if self.text.startswith(('"', "'")):
            return self.string()
        if self.text in ('true', 'false', 'null'):
            self.pos += 1
            return json.loads(self.tokens[self.pos - 1].text)
        return self.integer()

    def type_name(self) -> str:
        if self.eat('['):
            name = f'list({self.type_name()})'
            self.expect(']')
        else:
            name = self.name()
            if name in ('node', 'edge'):
                name = f'ref({name})'
        return f'optional({name})' if self.eat('?') else name

    def mark(self, path: str, t: Token):
        previous = self.doc.locations.get(path)
        if previous:
            raise t.error(f'duplicate {path} (first at {previous.line}:{previous.col})')
        self.doc.locations[path] = t

    def params(self, *, event=False) -> dict:
        self.expect('(')
        params = {}
        for t in self.items(')'):
            name = self.ident()
            if name in params or (not event and (name in _RESERVED or name.startswith('__mw_'))):
                raise t.error(f'duplicate or reserved parameter {name}')
            self.expect(':')
            params[name] = self.type_name()
        return params

    def named_argument(self) -> bool:
        if not IDENT.fullmatch(self.text) or self.tokens[self.pos + 1].text != ':':
            return False
        # Inside f(x:C.field) the colon selects C, whereas f(k: event.x)
        # supplies a named argument. A qualified function ends in ::name(.
        i = self.pos + 2
        if self.tokens[i].text == 'event' or not IDENT.fullmatch(self.tokens[i].text):
            return True
        if self.tokens[i + 1].text not in ('.', '::'):
            return True
        while self.tokens[i + 1].text == '.' and IDENT.fullmatch(self.tokens[i + 2].text):
            i += 2
        return (self.tokens[i + 1].text == '::' and i + 3 < len(self.tokens)
                and self.tokens[i + 3].text == '(')

    def arguments(self, *, positional=False) -> tuple[tuple[Expr, ...], tuple[str, ...]]:
        self.expect('(')
        args = []
        keys = {}
        for t in self.items(')'):
            if not positional and self.named_argument():
                key = self.ident()
                self.expect(':')
                if key in keys:
                    raise t.error(f'duplicate argument {key}')
                keys[key] = t
            args.append(self.expr())
        if keys and len(keys) != len(args):
            raise t.error('cannot mix positional and named arguments')
        return tuple(args), tuple(keys)

    def atom(self) -> Expr:
        t = self.here
        if self.eat('('):
            expr = self.expr()
            self.expect(')')
        elif self.text in ('not', '-'):
            self.pos += 1
            if t.text == '-' and self.text.isdigit():
                expr = Expr(t, 'literal', str(-self.uint(2**63)))
            else:
                expr = Expr(t, 'unary', t.text, (self.expr(3 if t.text == 'not' else 7),))
        elif self.text.isdigit():
            expr = Expr(t, 'literal', str(self.integer()))
        elif self.text.startswith(('"', "'")):
            expr = Expr(t, 'literal', json.dumps(self.string(), ensure_ascii=False))
        elif self.text in ('true', 'false', 'null'):
            self.pos += 1
            expr = Expr(t, 'literal', t.text)
        else:
            name = self.name()
            if name == 'event' and self.eat('.'):
                expr = Expr(t, 'var', 'event.' + self.ident())
            elif self.text == '(':
                args, keys = self.arguments(positional=name in BUILTINS)
                expr = Expr(t, 'call', name, args, keys)
            elif '.' in name:
                raise t.error('expected a qualified call')
            else:
                expr = Expr(t, 'var', name)
        while self.eat(':'):
            comp = self.here
            name = self.name()
            if self.text == '{':
                return Expr(comp, 'component', name, (expr,))
            self.expect('.')
            member = self.here
            name += '.' + self.ident()
            if self.text == '(':
                args, _ = self.arguments(positional=True)
                expr = Expr(member, 'method', name, (expr, *args))
            else:
                expr = Expr(member, 'field', name, (expr,))
        if self.text == '.':
            raise self.here.error('component access requires entity:Component.member')
        return expr

    def expr(self, minimum=1) -> Expr:
        lhs = self.atom()
        compared = False
        while (prec := PRECEDENCE.get(self.text, 0)) >= minimum:
            op = self.here
            self.pos += 1
            if prec == 4 and compared:
                raise op.error('chained comparison')
            compared |= prec == 4
            if op.text in ('has', 'lacks'):
                lhs = Expr(op, op.text, self.name(), (lhs,))
            else:
                lhs = Expr(op, 'binary', op.text, (lhs, self.expr(prec + 1)))
        return lhs

    def record(self) -> dict:
        self.expect('{')
        fields = {}
        for t in self.items('}'):
            key = self.ident()
            if key in fields:
                raise t.error(f'duplicate field {key}')
            fields[key] = self.expr() if self.eat(':') else Expr(t, 'var', key)
        return fields

    def block(self, *, action=False) -> tuple[list, list]:
        self.expect('{')
        guards = []
        if action:
            while self.eat('guard'):
                guards.append(self.expr())
        body = []
        while not self.eat('}'):
            t = self.here
            body.append((t, self.statement()))
        return guards, body

    def statement(self) -> dict:
        t = self.here
        op = self.ident()
        if op == 'guard':
            raise t.error('guard must precede action statements; use check here')
        if op == 'check':
            return dict(op='guard', expr=self.expr())
        if op == 'claim':
            target = self.expr()
            self.expect('path')
            return dict(op=op, target=target, path=self.path().split('.'))
        if op == 'call':
            call = self.atom()
            if call.kind != 'method':
                raise t.error('expected call entity:Component.Action(...)')
            return dict(op='call', call=call)
        if op in ('set', 'patch', 'step'):
            path = self.atom()
            if op == 'patch':
                if path.kind != 'component':
                    raise t.error('expected patch entity:Component { ... }')
                return dict(op=op, target=path.args[0], component=path.name, fields=self.record())
            if path.kind != 'field':
                raise t.error('expected entity:Component.field')
            comp, field = path.name.rsplit('.', 1)
            if op == 'set':
                self.expect('=')
                return dict(op='set_field', target=path.args[0], component=comp, field=field, value=self.expr())
            if self.action_params.keys() & {'start', 'end', 'checkpoint'}:
                raise t.error('step would shadow an action parameter: start, end or checkpoint')
            self.expect('to')
            target = self.expr()
            self.expect('using')
            step = dict(op='step_loop', clock=path.args[0], component=comp, field=field,
                        target=target, index=self.name())
            if self.eat('hook'):
                step['hook'] = self.name()
            self.expect('limit')
            return dict(step, max_steps=self.uint(), body=self.block()[1])
        if op == 'transfer':
            amount = self.expr()
            self.expect('from')
            src = self.expr()
            self.expect('to')
            dest = self.expr()
            self.expect('field')
            comp = self.name()
            self.expect('.')
            return {'op': op, 'amount': amount, 'from': src, 'to': dest, 'component': comp, 'field': self.ident()}
        if op == 'emit':
            return dict(op=op, occurrence=self.name(), fields=self.record())
        if op == 'deliver':
            return dict(op=op, channel=self.path(), fields=self.record())
        if op == 'barrier':
            if self.text not in ('ready', 'must_complete'):
                raise self.here.error('expected ready or must_complete')
            return dict(op=op, kind=self.ident(), reason=self.ident(), fields=self.record())
        if op == 'yield':
            self.expect('boundary')
            return dict(op='yield_boundary')
        if op == 'for':
            self.expect('node')
            self.expect('in')
            seed = self.expr()
            direction = {'->': 'outgoing', '<-': 'incoming', '<->': 'both'}.get(self.text)
            if not direction:
                raise self.here.error('expected ->, <- or <->')
            self.pos += 1
            graph = dict(op='neighbors', direction=direction, edge_filter={'primary_comp': self.name()})
            if self.eat('via'):
                graph['edge_guard'] = self.expr()
            if self.eat('where'):
                graph['node_filter'] = self.expr()
            if self.eat('depth'):
                graph.update(op='traverse', max_depth=self.uint())
            else:
                self.expect('scan')
                graph['limit'] = self.uint()
            self.expect('limit')
            return dict(op='for_each', seed=seed, graph=graph, limit=self.uint(), body=self.block()[1])
        raise t.error(f'unknown statement {op}; actions require call')

    def query(self) -> list:
        self.expect('{')
        body = []
        t = self.here
        if self.text in ('first', 'scan'):
            self.pos += 1
            source = dict(op='index_min' if t.text == 'first' else 'index_range', index=self.name())
            if self.eat('prefix'):
                source['prefix'] = list(self.arguments(positional=True)[0])
                if not source['prefix']:
                    raise t.error('empty prefix')
            for key in ('gt', 'lte'):
                if self.eat(key):
                    source[key] = self.expr()
            if t.text == 'scan':
                self.expect('limit')
                source['limit'] = self.uint()
            body.append((t, source))
        t = self.here
        self.expect('project')
        project = {'op': 'project'}
        if self.eat('where'):
            project['where'] = self.expr()
        project['fields'] = self.record()
        body.append((t, project))
        self.expect('}')
        return body

    def component(self, name: str) -> dict:
        self.expect('on')
        if self.text not in ('node', 'edge', 'any'):
            raise self.here.error('expected node, edge or any')
        spec = {'target': self.ident()}
        if self.eat('indexed'):
            spec['edge_index'] = True
        if self.eat('requires'):
            spec['requires'] = [self.name()]
            while self.eat(',') and self.text != '{':
                spec['requires'].append(self.name())
        fields = self.fields(f'components.{name}')
        if fields:
            spec['fields'] = fields
        return spec

    def fields(self, owner: str) -> dict:
        fields = {}
        self.expect('{')
        for t in self.items('}'):
            field = self.ident()
            self.mark(f'{owner}.fields.{field}', t)
            self.expect(':')
            schema = {'type': self.type_name()}
            for bound in ('min', 'max'):
                if self.eat(bound):
                    schema[bound] = self.integer()
            if self.eat('='):
                schema['default'] = self.literal()
            fields[field] = schema
        return fields

    def declaration(self):
        t = self.here
        kind = self.ident()
        if kind == 'on':
            rules = self.doc.setdefault('reactions', [])
            self.mark(f'reactions.{len(rules)}', t)
            rule = {'on': self.name()}
            if self.eat('when'):
                rule['where'] = self.expr()
            rule['body'] = self.block()[1]
            rules.append(rule)
            return
        section = _SECTIONS.get(kind)
        if kind in ('open', 'extend'):
            self.expect('enum')
            section = 'extend_enums' if kind == 'extend' else 'enums'
        elif section is None and kind not in ('property', 'fn'):
            raise t.error(f'unknown declaration {kind}')
        name = self.name() if kind == 'extend' else self.ident()
        owner = None
        if kind == 'component':
            spec = self.component(name)
        elif kind == 'facet':
            if self.text not in ('privileged', 'ordinary'):
                raise self.here.error('facet requires privileged or ordinary')
            spec = dict(privileged=self.ident() == 'privileged', fields=self.fields(f'{section}.{name}'))
        elif kind in ('enum', 'open', 'extend'):
            self.expect('{')
            spec = dict(values=[self.string() for _ in self.items('}')])
            if not spec['values']:
                raise t.error('empty enum')
            if kind == 'open':
                spec['open'] = True
        elif kind == 'index':
            self.expect('on')
            spec = dict(target=self.name())
            if self.eat('where'):
                spec['where'] = self.expr()
            self.expect('order')
            self.expect('by')
            self.expect('(')
            spec['order_by'] = [self.ident() for _ in self.items(')')]
            if not spec['order_by']:
                raise t.error('empty index order')
        elif kind == 'capability':
            self.expect('=')
            spec = dict(expr=self.expr())
        else:
            params = {} if kind == 'property' else self.params(event=kind == 'event')
            if kind == 'event':
                spec = dict(fields=params)
            elif kind == 'predicate':
                self.expect('=')
                spec = dict(params=params, expr=self.expr())
            elif kind == 'hook':
                self.expect('->')
                returns = self.type_name()
                self.expect('reduce')
                spec = dict(params=params, returns=returns, reducer=self.ident())
            elif kind in ('query', 'view'):
                spec = dict(params=params, body=self.query())
            elif kind in ('fn', 'property'):
                self.expect('on')
                owner = self.ident()
                self.expect('->')
                result = self.type_name()
                self.expect('{')
                self.expect('return')
                spec = dict(returns=result, expr=self.expr())
                self.expect('}')
            else:
                if self.eat('on'):
                    owner = self.ident()
                self.expect('requires')
                if self.text not in ('read', 'write', 'author', 'approve', 'export', 'system_sync'):
                    raise self.here.error('unknown action permission')
                perm = self.ident()
                self.action_params = params
                guards, body = self.block(action=True)
                self.action_params = {}
                spec = dict(params=params, required_perm=perm, body=body)
                if guards:
                    spec['guards'] = guards
        if owner:
            key = f'{owner}.{name}'
            self.mark(f'members.{key}', t)
            self.members[key] = Member(t, kind, owner, params, spec)
        else:
            self.mark(f'{section}.{name}', t)
            self.doc.setdefault(section, {})[name] = spec

    def header(self) -> dict:
        name = self.path()
        self.expect('@')
        return dict(id=name, version=self.uint())

    def parse(self):
        self.expect('pack')
        self.doc['pack'] = self.header()
        seen = set()
        while self.eat('use'):
            deps = self.doc.setdefault('requires', [])
            t = self.here
            header = self.header()
            if header['id'] in seen:
                raise t.error(f'duplicate dependency {header["id"]}')
            seen.add(header['id'])
            self.mark(f'requires.{len(deps)}', t)
            deps.append(header)
        while self.text:
            self.declaration()
