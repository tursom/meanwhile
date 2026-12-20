from dataclasses import dataclass
from typing import Annotated

from fastapi import FastAPI, Request
from pydantic import Field

from meanwhile.apps.collab import ChangeService, ImpactQueryService, ReviewService
from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.story import AuthorService, PlayService
from meanwhile.contracts import (
    ApplyOutcome, ApplyRequest, AuthorityToken, BudgetLimit, CommandBatch, ErrorCode, HorizonFrame,
    HorizonRequest, QueryOutcome, QueryRequest, ResumeRequest, Value,
)
from meanwhile.contracts.graph import GraphEditRequest, GraphEditResult, WorldGraphQuery, WorldGraphResult
from meanwhile.contracts.protocol import BarrierReplies, Committed, DTO, EphemeralBatch, Overlays, Search, Suspended, U64
from meanwhile.server.host import tenant, workspace, write
from meanwhile.server.policy import accept_tokens, policy

from .horizon import guide_service, pending_count
from .workspaces import item


class Apply(DTO):
    branch: str = 'main'
    expected_rev: U64
    expected_lock_id: str | None = None
    batch: CommandBatch
    refresh_horizon: HorizonRequest | None = None


class ApplyReceipt(Committed):
    horizon: HorizonFrame | None = Field(None, exclude_if=lambda v: v is None)
    after_hints: list[str] | None = Field(None, exclude_if=lambda v: v is None)


HttpApplyOutcome = Annotated[ApplyReceipt | Suspended, Field(discriminator='status')]


class AuthorApply(Apply):
    approval: str
    confirm: bool


class Query(DTO):
    branch: str = 'main'
    at: U64 | None = None
    expected_lock_id: str | None = None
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


@dataclass(frozen=True)
class Feedback:
    expected_rev: int
    actions: tuple[str, ...]
    refresh: HorizonRequest | None


@dataclass(frozen=True)
class Pending:
    token_id: str
    token: AuthorityToken
    branch: str
    topic: str | None
    feedback: Feedback | None = None


def remember(owner, key, result, pending: Pending):
    if 'continuation' in result:
        owner.pending[key, result['continuation']] = pending
    return result


def with_feedback(request, owner, key, branch, feedback: Feedback, preview, run):
    try:
        result = run()
    except MeanwhileError as error:
        if error.code == ErrorCode.GUARD_REJECTED:
            actions = feedback.actions
            if error.span:
                rule = error.span['rule'].split('.')
                target = f"{error.span['pack_id']}.{rule[1]}" if len(rule) > 1 and rule[0] == 'actions' else None
                actions = (target,) if target in actions else ()
            if len(actions) == 1:
                service = guide_service(request, owner, key)
                hints = service.action_hints(branch, feedback.expected_rev, actions, blocked=True)
                if hints:
                    error.context['hint'] = hints[0]
        raise

    if preview or result['status'] != 'committed':
        return result
    # The write and its event have already succeeded. A lens may have closed
    # during the action; never turn an optional refresh failure into a failed write.
    try:
        service = guide_service(request, owner, key)
        revision = result['revision']
        result['after_hints'] = service.action_hints(branch, revision, feedback.actions)
        if feedback.refresh is not None:
            refresh = feedback.refresh.model_copy(update={'branch': branch, 'at': revision})
            result['horizon'] = service.horizon(refresh, pending=pending_count(request, owner, key))
    except (MeanwhileError, OSError, ValueError):
        pass
    return result


def execute(request, key, body: Apply, op):
    preview = op in ('verify', 'author_preview') or body.batch.preview and op != 'author_apply'
    feedback = Feedback(body.expected_rev, tuple(c.action for c in body.batch.commands), body.refresh_horizon)

    def commit():
        service = owner.host.workspaces
        if body.batch.overlays or body.expected_lock_id is not None:
            owner.host.check_layout(key, body.branch, body.expected_rev, body.expected_lock_id)
        token = authority(request, key, writing=True, author=op.startswith('author'),
                          collab=op in ('change', 'review'))
        req = ApplyRequest(branch=body.branch, expected_rev=body.expected_rev, batch=body.batch, token=token)
        if op.startswith('author'):
            with owner.host.isolated(key) as isolated:
                author = AuthorService(isolated, owner.host.approval_key(key))
                if op == 'author_preview':
                    return author.preview(key, req)
                return author.apply(key, req, body.approval)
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
        topic = None if preview else request.state.policy.change_topic
        return remember(owner, key, result, Pending(request.state.principal.token_id, token, body.branch, topic, feedback))

    def run():
        if op in ('verify', 'author_preview'):
            return commit()
        return write(request, body, commit, key=key, branch=body.branch, preview=preview,
                       confirmed=isinstance(body, AuthorApply) and body.confirm)

    with workspace(request, key) as owner:
        result = with_feedback(request, owner, key, body.branch, feedback, preview, run)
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
        try:
            result = resume_pending(request, key, Resume(continuation=pending.continuation, payload=replies))
        except MeanwhileError as error:
            if not error.context.get('retryable'):
                raise
            break
    return result


def resume_pending(request, id, body):
    owner = tenant(request)
    p = request.state.principal
    key = (id, body.continuation)
    pending = owner.pending.get(key)

    def unknown():
        return MeanwhileError(ErrorCode.INVALID_CONTINUATION, 'unknown continuation', context={'retryable': False})

    if not pending or pending.token_id != p.token_id:
        raise unknown()

    def commit():
        # Another writer may have completed this wave while we waited for the lock.
        if owner.pending.get(key) is not pending:
            raise unknown()
        # Forward the current epoch so the kernel also retires revoked state.
        token = pending.token.model_copy(update={'auth_epoch': p.epoch})
        req = ResumeRequest(token=token, continuation=body.continuation, payload=body.payload)
        try:
            result = owner.host.workspaces.resume(id, req)
        except MeanwhileError as error:
            retryable = error.code == ErrorCode.INVALID_CONTINUATION and owner.pending.get(key) is pending
            error.context['retryable'] = retryable
            if not retryable:
                owner.pending.pop(key, None)
            raise
        owner.pending.pop(key, None)
        return remember(owner, id, result, pending)

    if pending.token.purpose == 'user_query':
        return commit()
    preview = pending.topic is None

    def run():
        return write(request, body, commit, key=id, branch=pending.branch,
                     preview=preview, change_topic=pending.topic)

    return with_feedback(request, owner, id, pending.branch, pending.feedback, preview, run)


def read(request, key, body: Query, op):
    with workspace(request, key) as owner:
        service = owner.host.workspaces
        token = authority(request, key)
        req = QueryRequest(token=token, **body.model_dump(exclude={'expected_lock_id'}))
        if body.overlays or body.expected_lock_id is not None:
            req.at = owner.host.check_layout(key, body.branch, body.at, body.expected_lock_id)
        if op == 'collab':
            state = request.app.state
            return ImpactQueryService(service, state.search, state.overlay).execute(key, req)
        if op == 'context':
            result = PlayService(service).context(key, req)
        else:
            result = service.query(key, req)
        pending = Pending(request.state.principal.token_id, token, req.branch, None)
        return remember(owner, key, result, pending)


def register(app: FastAPI):
    @app.post(item + '/apply')
    @policy(scope='game', change_topic='workspace.commit')
    def apply(request: Request, id: str, body: Apply) -> HttpApplyOutcome:
        return execute(request, id, body, 'apply')

    @app.post(item + '/query')
    @policy(scope='game')
    def query(request: Request, id: str, body: Query) -> QueryOutcome:
        return read(request, id, body, 'query')

    @app.post(item + '/graph')
    @policy(scope='game')
    def world_graph(request: Request, id: str, body: WorldGraphQuery) -> WorldGraphResult:
        with workspace(request, id) as owner:
            owner.host.open(id)
            token = authority(request, id)
            state = owner.host.engine.blueprint(id, {'cmd': 'blueprint_state', 'branch': body.branch, 'at': body.at})
            if body.expected_lock_id is not None and body.expected_lock_id != state['lock_id']:
                raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'blueprint lock changed')
            graph_req = body.model_dump(exclude={'branch', 'at', 'expected_lock_id'})
            graph_req['token'] = token.model_dump()
            raw = owner.host.engine.blueprint(id, {
                'cmd': 'blueprint_graph',
                'branch': body.branch,
                'at': state['revision'],
                'graph': graph_req,
            })
            return WorldGraphResult.model_validate({
                **raw,
                'branch': body.branch,
                'lock_id': state['lock_id'],
            })

    @app.post(item + '/graph/edit')
    @policy(scope='author', change_topic='workspace.commit')
    def edit_world_graph(request: Request, id: str, body: GraphEditRequest) -> GraphEditResult:
        with workspace(request, id) as owner:
            def commit():
                owner.host.open(id)
                token = authority(request, id, writing=True, author=True)
                state = owner.host.engine.blueprint(id, {'cmd': 'blueprint_state', 'branch': body.branch})
                if body.expected_lock_id is not None and body.expected_lock_id != state['lock_id']:
                    raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'blueprint lock changed')
                edit_req = {
                    'branch': body.branch,
                    'expected_rev': body.expected_rev,
                    'request_id': body.request_id,
                    'token': token.model_dump(),
                    'ops': [op.model_dump(by_alias=True) for op in body.ops],
                }
                raw = owner.host.engine.blueprint(id, {
                    'cmd': 'blueprint_graph_edit',
                    'branch': body.branch,
                    'expected_lock_id': body.expected_lock_id,
                    'graph_edit': edit_req,
                })
                return GraphEditResult.model_validate({
                    **raw,
                    'lock_id': state['lock_id'],
                }).model_dump(mode='json')

            return write(request, body, commit, key=id, branch=body.branch)

    @app.post(item + '/resume')
    @policy(scope='game', change_topic='workspace.commit')
    @accept_tokens('collab', 'author')
    def resume(request: Request, id: str, body: Resume) -> HttpApplyOutcome | QueryOutcome:
        with workspace(request, id):
            return resume_pending(request, id, body)

    @app.post(item + '/story/context')
    @policy(scope='game')
    def context(request: Request, id: str, body: Query) -> QueryOutcome:
        return read(request, id, body, 'context')

    @app.post(item + '/story/turns')
    @policy(scope='game', change_topic='workspace.commit')
    def turn(request: Request, id: str, body: Apply) -> HttpApplyOutcome:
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
    def apply_author(request: Request, id: str, body: AuthorApply) -> HttpApplyOutcome:
        return execute(request, id, body, 'author_apply')

    @app.post(item + '/collab/changes')
    @policy(scope='collab', change_topic='collab.changes')
    def changes(request: Request, id: str, body: Apply) -> HttpApplyOutcome:
        return execute(request, id, body, 'change')

    @app.post(item + '/collab/reviews')
    @policy(scope='collab', change_topic='collab.reviews')
    def reviews(request: Request, id: str, body: Apply) -> HttpApplyOutcome:
        return execute(request, id, body, 'review')

    @app.post(item + '/collab/impact')
    @policy(scope='collab')
    def impact(request: Request, id: str, body: Query) -> QueryOutcome:
        return read(request, id, body, 'collab')

    @app.post(item + '/collab/search')
    @policy(scope='collab')
    def search(request: Request, id: str, body: Query) -> QueryOutcome:
        return read(request, id, body, 'collab')
