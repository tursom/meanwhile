"""Tokens and source locations for the .mw authoring frontend."""
from __future__ import annotations

import re
from dataclasses import dataclass


class MwError(ValueError):
    def __init__(self, here: Token, message: str):
        self.filename = here.filename
        self.line = here.line
        self.col = here.col
        self.message = message
        super().__init__(f'{self.filename}:{self.line}:{self.col}: {message}')


@dataclass(frozen=True, slots=True)
class Token:
    text: str
    filename: str
    line: int
    col: int

    def error(self, message: str) -> MwError:
        return MwError(self, message)


_ID = r'[a-zA-Z_][a-zA-Z_0-9]*'
IDENT = re.compile(_ID)
_TOKEN = re.compile(rf'\s+|//[^\n]*|{_ID}|[0-9]+|"(?:[^"\\\r\n]|\\["\\nrt])*"|'
                    r"'(?:[^'\\\r\n]|\\['\\nrt])*'|"
                    r'::|<->|->|<-|==|!=|<=|>=|[.{}()\[\],:@?=+*/%<>-]')


def tokenize(source: str, filename: str) -> list[Token]:
    if len(source) > 2**20:
        raise MwError(Token('', filename, 1, 1), 'source exceeds 1 Mi characters')
    result = []
    line = col = 1
    depth = 0
    pos = 0
    while pos < len(source):
        match = _TOKEN.match(source, pos)
        if not match:
            char = source[pos]
            message = 'invalid or unterminated string' if char in ('"', "'") else f'unexpected character {char!r}'
            raise MwError(Token(char, filename, line, col), message)
        text = match[0]
        if not text.isspace() and not text.startswith('//'):
            token = Token(text, filename, line, col)
            if len(result) >= 100_000:
                raise token.error('too many tokens')
            if text in ('(', '{', '['):
                depth += 1
                if depth > 96:
                    raise token.error('source nesting limit exceeded')
            elif text in (')', '}', ']'):
                depth -= 1
            result.append(token)
        if '\n' in text:
            line += text.count('\n')
            col = len(text) - text.rindex('\n')
        else:
            col += len(text)
        pos = match.end()
    result.append(Token('', filename, line, col))
    return result


class Document(dict):
    """Locations are Python-side metadata, never fields of the serialized blueprint."""
    def __init__(self, start: Token):
        super().__init__(format='meanwhile.blueprint/2')
        self.locations = {'': start}
        self.external_calls: list[tuple[Token, str, tuple[str, ...], int]] = []
        self.validation_actions: dict[str, dict] = {}

    def locate(self, rule: str) -> Token:
        path = rule.removeprefix(self['pack']['id'] + '.').replace('[', '.').replace(']', '')
        while path not in self.locations:
            path = path.rpartition('.')[0]
        return self.locations[path]


def check_calls(documents: list[dict]):
    # v2 stores positional calls. Check cross-pack argument labels before
    # that information is lost when serializing a mixed .mw/YAML library.
    sources = [doc for doc in documents if isinstance(doc, Document) and doc.external_calls]
    if not sources:
        return
    packs = {doc['pack']['id']: doc for doc in documents}
    for doc in sources:
        for token, name, keys, arity in doc.external_calls:
            package, _, local = name.rpartition('.')
            target = packs.get(package, {})
            if local in target.get('predicates', {}):
                expected = target['predicates'][local].get('params', {})
                if len(expected) != arity or set(keys) != set(expected):
                    raise token.error(f'{name} expects named arguments: {", ".join(expected)}')
            elif local in target.get('capabilities', {}) and keys:
                raise token.error(f'{name} expects positional arguments')


@dataclass(frozen=True, slots=True)
class Expr:
    token: Token
    kind: str
    name: str = ''
    args: tuple[Expr, ...] = ()
    # Names in source order, only for named predicate calls.
    keys: tuple[str, ...] = ()


@dataclass(slots=True)
class Member:
    token: Token
    kind: str
    component: str
    params: dict[str, str]
    spec: dict
