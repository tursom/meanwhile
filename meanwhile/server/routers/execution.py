from typing import Annotated

from fastapi import FastAPI, Request
from pydantic import Field

from meanwhile.apps.collab import ChangeService, ImpactQueryService, ReviewService
from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.story import AuthorService, PlayService
from meanwhile.contracts import (
    ApplyOutcome, ApplyRequest, BudgetLimit, CommandBatch, ErrorCode, QueryOutcome,
    QueryRequest, ResumeRequest, Value,
)
from meanwhile.contracts.protocol import BarrierReplies, DTO, EphemeralBatch, Overlays, Search, Suspended, U64
from meanwhile.server.host import tenant, write
from meanwhile.server.policy import accept_tokens, policy

from .workspaces import item


class Apply(DTO):
    branch: str = 'main'
    expected_rev: U64
    batch: CommandBatch


class AuthorApply(Apply):
    approval: str
    confirm: bool


class Query(DTO):
    branch: str = 'main'
    at: U64 | None = None
    query: str
    params: dict[str, Value] = Field(default_factory=dict)
    overlays: list[EphemeralBatch] = Field(default_factory=list)
    budget: BudgetLimit = Field(default_factory=BudgetLimit)


class Resume(DTO):
    continuation: str
    payload: Annotated[BarrierReplies | Overlays | Search, Field(discriminator='kind')]


def authority(request, key, *, writing=False, author=False, collab=False):
    p = request.state.principal
    perms = ['read']
    if writing:
        perms.append('write')
    if author:
        perms.append('author')
    if collab:
        perms.append('approve')
    return tenant(request).host.authority(key, p.user_id, p.epoch, perms, write=writing)


def remember(request, key, result, token, branch, preview):
    if 'continuation' in result:
        p = request.state.principal
        tenant(request).pending[key, result['continuation']] = (p.token_id, token, branch, preview)
    return result


def execute(request, key, body: Apply, op):
    owner = tenant(request)
    service = owner.host.workspaces
    preview = op in ('verify', 'author_preview') or body.batch.preview and op != 'author_apply'

    def commit():
        token = authority(request, key, writing=True, author=op.startswith('author'),
                          collab=op in ('change', 'review'))
        req = ApplyRequest(branch=body.branch, expected_rev=body.expected_rev, batch=body.batch, token=token)
        if op.startswith('author'):
            author = AuthorService(service, owner.host.approval_key(key))
            if op == 'author_preview':
                return author.preview(key, req)
            result = author.apply(key, req, body.approval)
        elif op == 'change':
            result = ChangeService(service).submit(key, req)
        elif op == 'review':
            result = ReviewService(service).submit(key, req)
        elif op == 'verify':
            result = PlayService(service).verify(key, req)
        elif op == 'turn':
            result = PlayService(service).turn(key, req)
        else:
            result = service.apply(key, req)
        return remember(request, key, result, token, body.branch, preview)

    if op in ('verify', 'author_preview'):
        return commit()
    result = write(request, body, commit, key=key, branch=body.branch, preview=preview,
                   confirmed=isinstance(body, AuthorApply) and body.confirm)
    if op == 'turn' and not preview:
        return orchestrate(request, key, result)
    return result


def orchestrate(request, key, result):
    """No disk reservation or writer lock is held while awaiting the external model."""
    state = request.app.state
    p = request.state.principal
    for _ in range(8):
        if result['status'] != 'suspended' or state.orchestration is None:
            break
        pending = Suspended.model_validate(result)
        if not pending.barriers or any(t.reason not in state.inference_reasons for t in pending.barriers):
            break
        if not state.accounts.current(p, p.user_id, p.epoch):
            raise MeanwhileError(ErrorCode.AUTH_EPOCH_EXPIRED, 'credentials changed')
        try:
            replies = state.orchestration.answer(p.user_id, pending.barriers)
        except (MeanwhileError, OSError, ValueError):
            # Preserve the native continuation for an explicit answer.
            break
        result = resume_pending(request, key, Resume(continuation=pending.continuation, payload=replies))
    return result


def resume_pending(request, id, body):
    owner = tenant(request)
    p = request.state.principal
    key = (id, body.continuation)
    pending = owner.pending.get(key)
    if not pending or pending[0] != p.token_id:
        raise MeanwhileError(ErrorCode.INVALID_CONTINUATION, 'unknown continuation')
    _, token, branch, preview = pending
    if p.epoch != token.auth_epoch:
        raise MeanwhileError(ErrorCode.AUTH_EPOCH_EXPIRED, 'credentials changed')

    def commit():
        req = ResumeRequest(token=token, continuation=body.continuation, payload=body.payload)
        result = owner.host.workspaces.resume(id, req)
        owner.pending.pop(key, None)
        return remember(request, id, result, token, branch, preview)

    if token.purpose == 'user_query':
        return commit()
    return write(request, body, commit, key=id, branch=branch, preview=preview)


def read(request, key, body: Query, op):
    service = tenant(request).host.workspaces
    token = authority(request, key)
    req = QueryRequest(token=token, **body.model_dump())
    if op == 'collab':
        state = request.app.state
        return ImpactQueryService(service, state.search, state.overlay).execute(key, req)
    if op == 'context':
        result = PlayService(service).context(key, req)
    else:
        result = service.query(key, req)
    return remember(request, key, result, token, req.branch, True)


def register(app: FastAPI):
    @app.post(item + '/apply')
    @policy(scope='game', change_topic='workspace.commit')
    def apply(request: Request, id: str, body: Apply) -> ApplyOutcome:
        return execute(request, id, body, 'apply')

    @app.post(item + '/query')
    @policy(scope='game')
    def query(request: Request, id: str, body: Query) -> QueryOutcome:
        return read(request, id, body, 'query')

    @app.post(item + '/resume')
    @policy(scope='game', change_topic='workspace.commit')
    @accept_tokens('collab', 'author')
    def resume(request: Request, id: str, body: Resume) -> ApplyOutcome | QueryOutcome:
        return resume_pending(request, id, body)

    @app.post(item + '/story/context')
    @policy(scope='game')
    def context(request: Request, id: str, body: Query) -> QueryOutcome:
        return read(request, id, body, 'context')

    @app.post(item + '/story/turns')
    @policy(scope='game', change_topic='workspace.commit')
    def turn(request: Request, id: str, body: Apply) -> ApplyOutcome:
        return execute(request, id, body, 'turn')

    @app.post(item + '/story/turns/verify')
    @policy(scope='game')
    def verify(request: Request, id: str, body: Apply) -> ApplyOutcome:
        return execute(request, id, body, 'verify')

    @app.post(item + '/story/author/preview')
    @policy(scope='author')
    def preview_author(request: Request, id: str, body: Apply):
        return execute(request, id, body, 'author_preview')

    @app.post(item + '/story/author/apply')
    @policy(scope='author', change_topic='workspace.commit', require_confirmation=True)
    def apply_author(request: Request, id: str, body: AuthorApply) -> ApplyOutcome:
        return execute(request, id, body, 'author_apply')

    @app.post(item + '/collab/changes')
    @policy(scope='collab', change_topic='collab.changes')
    def changes(request: Request, id: str, body: Apply) -> ApplyOutcome:
        return execute(request, id, body, 'change')

    @app.post(item + '/collab/reviews')
    @policy(scope='collab', change_topic='collab.reviews')
    def reviews(request: Request, id: str, body: Apply) -> ApplyOutcome:
        return execute(request, id, body, 'review')

    @app.post(item + '/collab/impact')
    @policy(scope='collab')
    def impact(request: Request, id: str, body: Query) -> QueryOutcome:
        return read(request, id, body, 'collab')

    @app.post(item + '/collab/search')
    @policy(scope='collab')
    def search(request: Request, id: str, body: Query) -> QueryOutcome:
        return read(request, id, body, 'collab')
