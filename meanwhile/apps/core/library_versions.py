"""Persist the active catalog and historical upgrade candidates in one publication."""
from copy import deepcopy

from pydantic import TypeAdapter

from meanwhile.apps.ports import EnginePort
from meanwhile.contracts import ErrorCode
from meanwhile.contracts.blueprints import BlueprintDependency

from .library import LibraryService
from .workspace import MeanwhileError, canonical, digest


class VersionedLibrary(LibraryService):
    def __init__(self, engine: EnginePort, documents: list[dict] | dict, *,
                 builtin_ids: frozenset[str] = frozenset(),
                 source_ids: frozenset[str] = frozenset()):
        # Legacy libraries and bundled defaults are just the active list.
        if isinstance(documents, list):
            documents = {'active': documents, 'history': []}
        super().__init__(engine, documents['active'], builtin_ids=builtin_ids, source_ids=source_ids)
        self.versions = {key: {doc['pack']['version']: doc} for key, doc in self.packs.items()}
        for doc in documents['history']:
            key, version = doc['pack']['id'], doc['pack']['version']
            if key not in self.versions or version in self.versions[key]:
                raise MeanwhileError(ErrorCode.STORAGE_CORRUPT, 'ambiguous library history')
            self.versions[key][version] = doc

    def _archive(self) -> list[dict]:
        return [doc for key, versions in sorted(self.versions.items())
                for version, doc in sorted(versions.items()) if version != self.packs[key]['pack']['version']]

    def encode(self) -> bytes:
        return canonical({'active': list(self.packs.values()), 'history': self._archive()})

    def catalog(self) -> dict:
        result = super().catalog()
        if history := self._archive():
            result['revision'] = digest([self.packs, history])
        return result

    def resolve(self, roots: list[str]) -> list[dict]:
        # A root means the active release. A dependency means its exact integer version,
        # including during publication of a coordinated set of upgrades one at a time.
        selected = {}
        pending = [(key, None) for key in roots]
        while pending:
            key, version = pending.pop()
            doc = self.packs.get(key) if version is None else self.versions.get(key, {}).get(version)
            if not doc:
                raise MeanwhileError(ErrorCode.NOT_FOUND, f'unknown package {key} version {version}')
            if key in selected:
                if selected[key] is not doc:
                    raise MeanwhileError(ErrorCode.COMPILE_ERROR, f'conflicting package versions for {key}')
                continue
            selected[key] = doc
            pending.extend((d['id'], d['version']) for d in doc.get('requires', []))
        return [deepcopy(selected[key]) for key in sorted(selected)]

    def edit(self, pkg: str, document: dict | None, expected_revision: str, *,
             source_ids: frozenset[str] | None = None) -> 'VersionedLibrary':
        self.check_writable(pkg, removing=document is None)
        if self.catalog()['revision'] != expected_revision:
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'library changed')
        active = self.packs.copy()
        if document is None:
            if not active.pop(pkg, None):
                raise MeanwhileError(ErrorCode.NOT_FOUND, 'unknown package')
        else:
            header = BlueprintDependency.model_validate(document.get('pack'))
            if header.id != pkg:
                raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'package id mismatch')
            TypeAdapter(list[BlueprintDependency]).validate_python(document.get('requires', []), strict=True)
            active[pkg] = document
        # A deletion removes all versions. Replacing a version withdraws its old digest.
        history = [doc for key, versions in self.versions.items() if key in active
                   for version, doc in versions.items() if version != active[key]['pack']['version']]
        next_sources = self.source_ids if source_ids is None else source_ids
        if document is None:
            next_sources = next_sources - {pkg}
        revised = VersionedLibrary(self.engine, {'active': list(active.values()), 'history': history},
                                   builtin_ids=self.builtin_ids, source_ids=next_sources)
        split = any(d['id'] in active and active[d['id']]['pack']['version'] != d['version']
                    for doc in active.values() for d in doc.get('requires', []))
        if split:
            # The active list cannot compile as a single lock. Still compile every active
            # root with its own closure, including dependents of a same-version edit.
            for key in active:
                self.engine.compile_blueprint(revised.resolve([key]))
        else:
            self.engine.compile_blueprint(list(active.values()))
        return revised
