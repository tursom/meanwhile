"""Compile complete pack sets and project the compiler's public metadata."""
from copy import deepcopy

from meanwhile.apps.ports import EnginePort
from meanwhile.contracts import CompiledSummary, ErrorCode

from .workspace import MeanwhileError, digest


PROTECTED_PREFIXES = ('std.', 'rpg.', 'km.', 'rules.', 'story.')


def _pack_title(doc: dict) -> str | None:
    guide = doc.get('guide')
    if isinstance(guide, dict):
        title = guide.get('title')
        if isinstance(title, str) and title.strip():
            return title.strip()
    return None


class LibraryService:
    def __init__(self, engine: EnginePort, documents: list[dict], *,
                 builtin_ids: frozenset[str] = frozenset(),
                 source_ids: frozenset[str] = frozenset()):
        self.engine = engine
        self.builtin_ids = builtin_ids
        self.source_ids = source_ids
        self.packs = {doc['pack']['id']: deepcopy(doc) for doc in documents}
        if len(self.packs) != len(documents):
            raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'duplicate package')

    def is_builtin(self, pkg: str) -> bool:
        return pkg in self.builtin_ids

    def check_writable(self, pkg: str, *, removing: bool = False) -> None:
        if self.is_builtin(pkg):
            raise MeanwhileError(
                ErrorCode.UNAUTHORIZED,
                'builtin package is read-only; save as a new user package',
                context={'forbidden': True, 'reason': 'builtin_read_only', 'package': pkg},
            )
        # Only block reserved prefixes for brand-new packs so existing user packs
        # created before this rule (e.g. legacy story.*) remain editable.
        if (not removing and pkg not in self.packs
                and any(pkg.startswith(prefix) for prefix in PROTECTED_PREFIXES)):
            raise MeanwhileError(
                ErrorCode.UNAUTHORIZED,
                'reserved package namespace; use a custom prefix such as my.*',
                context={'forbidden': True, 'reason': 'protected_namespace', 'package': pkg},
            )

    def catalog(self) -> dict:
        return {'revision': digest(self.packs), 'packs': [
            {
                **self.packs[key]['pack'],
                'requires': self.packs[key].get('requires', []),
                'digest': digest(self.packs[key]),
                'origin': 'builtin' if self.is_builtin(key) else 'user',
                'editable': not self.is_builtin(key),
                'has_mw_source': key in self.source_ids,
                'title': _pack_title(self.packs[key]),
            } for key in sorted(self.packs)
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
        self.check_writable(pkg, removing=document is None)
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
        return LibraryService(self.engine, list(updated.values()),
                              builtin_ids=self.builtin_ids, source_ids=self.source_ids)


class StudioService:
    def __init__(self, engine: EnginePort):
        self.engine = engine

    def schema(self, documents: list[dict]) -> CompiledSummary:
        return CompiledSummary.model_validate(self.engine.compile_blueprint(documents))
