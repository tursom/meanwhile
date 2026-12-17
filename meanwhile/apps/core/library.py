"""Compile complete pack sets and project the compiler's public metadata."""
from copy import deepcopy

from meanwhile.apps.ports import EnginePort
from meanwhile.contracts import CompiledSummary, ErrorCode

from .workspace import MeanwhileError, digest


class LibraryService:
    def __init__(self, engine: EnginePort, documents: list[dict]):
        self.engine = engine
        self.packs = {doc['pack']['id']: deepcopy(doc) for doc in documents}
        if len(self.packs) != len(documents):
            raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'duplicate package')

    def catalog(self) -> dict:
        return {'revision': digest(self.packs), 'packs': [
            {**self.packs[key]['pack'], 'requires': self.packs[key].get('requires', []),
             'digest': digest(self.packs[key])} for key in sorted(self.packs)
        ]}

    def resolve(self, roots: list[str]) -> list[dict]:
        selected = {}
        pending = list(roots)
        while pending:
            key = pending.pop()
            if key in selected:
                continue
            if key not in self.packs:
                raise MeanwhileError(ErrorCode.NOT_FOUND, f'unknown package {key}')
            doc = selected[key] = self.packs[key]
            pending.extend(dep['id'] for dep in doc.get('requires', []))
        return [deepcopy(selected[k]) for k in sorted(selected)]

    def edit(self, pkg: str, document: dict | None, expected_revision: str) -> 'LibraryService':
        if digest(self.packs) != expected_revision:
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'library changed')
        updated = dict(self.packs)
        if document is None:
            if pkg not in updated:
                raise MeanwhileError(ErrorCode.NOT_FOUND, 'unknown package')
            del updated[pkg]
        else:
            header = document.get('pack')
            if not isinstance(header, dict) or header.get('id') != pkg:
                raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'package id mismatch')
            updated[pkg] = document
        # Check reverse dependencies as well before publishing the replacement.
        self.engine.compile_blueprint(list(updated.values()))
        return LibraryService(self.engine, list(updated.values()))


class StudioService:
    def __init__(self, engine: EnginePort):
        self.engine = engine

    def schema(self, documents: list[dict]) -> CompiledSummary:
        return CompiledSummary.model_validate(self.engine.compile_blueprint(documents))
