"""Construct meanwhile.blueprint/2 documents and validate them with the Rust compiler."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any, Self

from meanwhile.contracts import CompiledSummary
from meanwhile.contracts.protocol import finite_float

from .mw import MwError, check_calls, compile_mw, parse_mw

Document = dict[str, Any]
_UNSET = object()


def _enum_values(values: Sequence[str]) -> list[str]:
    if isinstance(values, str):
        raise TypeError('expected a sequence of enum values, not a single string')
    return list(values)


def _field_default(value: Any) -> Any:
    if isinstance(value, list):
        return [_field_default(item) for item in value]
    return finite_float(value) if type(value) is float else value


def field(type_name: str, *, default: Any = _UNSET, min: int | None = None,
          max: int | None = None) -> Document:
    """Float defaults use finite binary64. Omitted and explicit null defaults are distinct."""
    spec: Document = {'type': type_name}
    if default is not _UNSET:
        spec['default'] = _field_default(default)
    if min is not None:
        spec['min'] = min
    if max is not None:
        spec['max'] = max
    return spec


def statement(op: str, **fields: Any) -> Document:
    """An action, reaction, query or graph operation with its wire field names."""
    return {'op': op, **fields}


class Blueprint:
    def __init__(self, pack_id: str, version: int = 1):
        self._doc: Document = {
            'format': 'meanwhile.blueprint/2',
            'pack': {'id': pack_id, 'version': version},
        }

    def document(self) -> Document:
        """Snapshot the AST without retaining mutable references into the builder."""
        return deepcopy(self._doc)

    def require(self, pack_id: str, version: int = 1) -> Self:
        self._doc.setdefault('requires', []).append({'id': pack_id, 'version': version})
        return self

    def _add(self, section: str, name: str, **spec: Any) -> Self:
        definitions = self._doc.setdefault(section, {})
        if name in definitions:
            raise ValueError(f'duplicate declaration {section}.{name}')
        definitions[name] = deepcopy(spec)
        return self

    def enum(self, name: str, values: Sequence[str], *, open: bool = False) -> Self:
        return self._add('enums', name, open=open, values=_enum_values(values))

    def extend_enum(self, name: str, values: Sequence[str]) -> Self:
        return self._add('extend_enums', name, values=_enum_values(values))

    def component(self, name: str, *, target: str, fields: Mapping[str, Document],
                  **options: Any) -> Self:
        return self._add('components', name, target=target, fields=dict(fields), **options)

    def capability(self, name: str, expr: str, **options: Any) -> Self:
        return self._add('capabilities', name, expr=expr, **options)

    def scope_facet(self, name: str, *, privileged: bool, fields: Mapping[str, Document]) -> Self:
        return self._add('scope_facets', name, privileged=privileged, fields=dict(fields))

    def index(self, name: str, *, target: str, order_by: Sequence[str],
              where: str | None = None) -> Self:
        return self._add('indexes', name, target=target, order_by=list(order_by), where=where)

    def search_index(self, name: str, *, target: str, fields: Sequence[str],
                     analyzers: Sequence[str], scope_partitioned: bool = True) -> Self:
        return self._add('search_indexes', name, target=target, fields=list(fields),
                         analyzers=list(analyzers), scope_partitioned=scope_partitioned)

    def extension_point(self, name: str, *, params: Mapping[str, str], returns: str,
                        reducer: str, **options: Any) -> Self:
        return self._add('extension_points', name, params=dict(params), returns=returns,
                         reducer=reducer, **options)

    def occurrence(self, name: str, fields: Mapping[str, str]) -> Self:
        return self._add('occurrences', name, fields=dict(fields))

    def predicate(self, name: str, expr: str, **options: Any) -> Self:
        return self._add('predicates', name, expr=expr, **options)

    def action(self, name: str, *, required_perm: str, body: Sequence[Document],
               **options: Any) -> Self:
        return self._add('actions', name, required_perm=required_perm, body=list(body), **options)

    def reaction(self, on: str, *, body: Sequence[Document], where: str | None = None) -> Self:
        rule = {'on': on, 'where': where, 'body': list(body)}
        self._doc.setdefault('reactions', []).append(deepcopy(rule))
        return self

    def query(self, name: str, *, body: Sequence[Document], **options: Any) -> Self:
        return self._add('queries', name, body=list(body), **options)

    def view(self, name: str, *, body: Sequence[Document], **options: Any) -> Self:
        return self._add('views', name, body=list(body), **options)

    def compile(self, *dependencies: Blueprint | Document) -> CompiledSummary:
        return compile_blueprint([*dependencies, self])


def compile_blueprint(docs: Sequence[Blueprint | Document]) -> CompiledSummary:
    """Compile a complete dependency set. Semantic checks belong to PlanCache."""
    import meanwhile_v2
    import msgpack

    documents = [doc.document() if isinstance(doc, Blueprint) else doc for doc in docs]
    check_calls(documents)
    summary = meanwhile_v2.compile_blueprint(msgpack.packb(documents, use_bin_type=True))
    return CompiledSummary.model_validate(msgpack.unpackb(summary, raw=False))


__all__ = ['Blueprint', 'compile_blueprint', 'field', 'statement', 'MwError', 'parse_mw', 'compile_mw']
