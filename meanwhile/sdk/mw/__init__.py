"""Parse .mw text without running user code. Semantic validation belongs to Rust."""
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from meanwhile.contracts import CompiledSummary

from .lower import Lower
from .parser import Parser
from .syntax import Document, MwError

__all__ = ['MwError', 'parse_mw', 'compile_mw']

if TYPE_CHECKING:
    from .. import Blueprint


def parse_mw(source: str, *, filename: str = '<mw>') -> Document:
    """Lower one .mw file to an ordinary serializable meanwhile.blueprint/2 document."""
    parser = Parser(source, filename)
    try:
        parser.parse()
        return Lower(parser).lower()
    except RecursionError as exc:
        raise parser.here.error('source nesting limit exceeded') from exc


def compile_mw(source: str, *, filename: str = '<mw>',
               dependencies: Sequence[Blueprint | dict] = ()) -> CompiledSummary:
    """Check one source and its complete dependencies, reporting .mw locations."""
    import meanwhile_v2
    from .. import compile_blueprint

    doc = parse_mw(source, filename=filename)
    docs = [*dependencies, doc]
    try:
        if any(isinstance(d, Document) and d.validation_actions for d in docs):
            # Check otherwise unreachable member bodies in a throwaway compile.
            # Never return, export or open a store with these synthetic entries.
            compile_blueprint([
                {**d, 'actions': {**d.get('actions', {}), **d.validation_actions}}
                if isinstance(d, Document) and d.validation_actions else d for d in docs
            ])
        return compile_blueprint(docs)
    except meanwhile_v2.MeanwhileNativeError as exc:
        span = exc.span or {}
        rule = span.get('rule', '')
        pack = span.get('pack_id', doc['pack']['id'])
        owner = next((d for d in docs if isinstance(d, Document) and d['pack']['id'] == pack), doc)
        raise owner.locate(rule).error(f'{exc.code} {pack} {rule}: {exc.detail}') from exc
