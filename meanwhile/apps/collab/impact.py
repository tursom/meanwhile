"""Drive query continuations. The runtime owns grounding, fallback and completeness."""
from pydantic import TypeAdapter, ValidationError

from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.ports import OverlayAdapterPort, SearchPort
from meanwhile.contracts import AuthorityToken, ErrorCode, QueryOutcome, QueryRequest, ResumeRequest
from meanwhile.contracts.protocol import (
    LoadedOverlay, LoadedSearch, MissingOverlay, MissingSearch, NeedsOverlay, NeedsSearch,
    Overlays, Persistent, Search,
)

_outcome = TypeAdapter(QueryOutcome)
_MAX_ROUNDS = 16
_MAX_REQUESTS = 128


class ImpactQueryService:
    def __init__(self, workspaces: WorkspaceService, search: SearchPort | None = None,
                 overlay: OverlayAdapterPort | None = None):
        self.workspaces = workspaces
        self.search = search
        self.overlay = overlay

    def execute(self, id: str, req: QueryRequest) -> dict:
        # Pin authority across all waves, including time spent in external adapters.
        req = req.model_copy(deep=True)
        token = req.token
        if not token.principal.strip():
            raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'missing principal')
        readable = {scope for scope, grant in token.scope_grants.items() if 'read' in grant.perms}
        seen = set()
        remaining = _MAX_REQUESTS
        result = self.workspaces.query(id, req)
        while True:
            try:
                outcome = _outcome.validate_python(result)
            except ValidationError:
                raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'invalid query outcome') from None
            if outcome.status == 'done':
                return result
            if not outcome.continuation or outcome.continuation in seen or not outcome.requests:
                raise MeanwhileError(ErrorCode.INVALID_CONTINUATION, 'invalid query continuation')
            remaining -= len(outcome.requests)
            if len(seen) >= _MAX_ROUNDS or remaining < 0:
                raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'external query limit reached')
            seen.add(outcome.continuation)
            try:
                if isinstance(outcome, NeedsSearch):
                    payload = self._search(outcome, token, readable, req.at)
                else:
                    payload = self._overlays(outcome, token, readable)
            except ValidationError:
                raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'invalid external query response') from None
            reply = ResumeRequest(token=token, continuation=outcome.continuation, payload=payload)
            result = self.workspaces.resume(id, reply)

    def _search(self, wave: NeedsSearch, token: AuthorityToken, readable: set[str],
                at: int | None) -> Search:
        # Check the whole wave before disclosing any query text to an adapter.
        for request in wave.requests:
            if not request.authorized_scopes or not readable.issuperset(request.authorized_scopes):
                raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'search outside readable scopes')
            if at is not None and request.snapshot_rev != at:
                raise MeanwhileError(ErrorCode.INVALID_CONTINUATION, 'search snapshot mismatch')

        chunks = []
        for request in wave.requests:
            if self.search is not None:
                try:
                    chunks.append(self.search.search(principal=token.principal, req=request.model_dump()))
                    continue
                except OSError:
                    pass
            chunks.append(MissingSearch(kind='unavailable', search_index=request.search_index, reason='offline'))

        payload = Search(kind='search', chunks=chunks)
        for request, chunk in zip(wave.requests, payload.chunks, strict=True):
            if chunk.search_index != request.search_index:
                raise MeanwhileError(ErrorCode.INVALID_CONTINUATION, 'search index mismatch')
            if isinstance(chunk, LoadedSearch):
                if chunk.indexed_rev > request.snapshot_rev or len(chunk.hits) > request.limit:
                    raise MeanwhileError(ErrorCode.INVALID_CONTINUATION, 'search exceeded snapshot or limit')
                scopes = set(request.authorized_scopes)
                for hit in chunk.hits:
                    if not isinstance(hit.entity, Persistent) or hit.entity.scope not in scopes:
                        raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'search hit outside requested scopes')
        return payload

    def _overlays(self, wave: NeedsOverlay, token: AuthorityToken, readable: set[str]) -> Overlays:
        if any(request.authority_scope not in readable for request in wave.requests):
            raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'overlay outside readable scopes')

        chunks = []
        for request in wave.requests:
            if self.overlay is not None:
                try:
                    chunks.append(self.overlay.fetch_overlay(principal=token.principal, req=request.model_dump()))
                    continue
                except OSError:
                    pass
            chunks.append(MissingOverlay(kind='unavailable', evidence_ref=request.evidence_ref, reason='offline'))

        payload = Overlays(kind='overlays', chunks=chunks)
        for request, chunk in zip(wave.requests, payload.chunks, strict=True):
            if chunk.evidence_ref != request.evidence_ref:
                raise MeanwhileError(ErrorCode.INVALID_CONTINUATION, 'overlay evidence mismatch')
            if isinstance(chunk, LoadedOverlay):
                if chunk.batch.authority_scope != request.authority_scope:
                    raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'overlay scope mismatch')
                for edge in chunk.batch.anchor_edges:
                    for ref in (edge.src_ref, edge.dst_ref):
                        if isinstance(ref, Persistent) and ref.scope not in readable:
                            raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'overlay anchor outside readable scopes')
        return payload
