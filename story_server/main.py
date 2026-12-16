"""Story Engine Server: one HTTP listener for gameplay and Admin."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager, nullcontext
import os
import re
import time
from typing import Any, Literal

from anyio import to_thread
from anyio.lowlevel import RunVar
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import ROOT, access, identity
from .accounts import Accounts, AccountError
from .capacity import Scheduler, disk_check
from .service import Gameplay, SQLiteRepository, QUERIES
from .studio import Preview, PreviewResult, Studio, StudioGraph
from .assistant import router as assistant_router
from .turn_execution import router as execution_router
from .maintenance import router as maintenance_router
from .save_export import router as save_export_router
from .workshop import router as workshop_router
from .workshop_trust import router as trust_router
from admin.routes import app as management
from author_contract import Draft as AuthorDraft
import setting
import blob_slots
import story
import user_scope


class Submission(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: str = Field(pattern='^[0-9a-f]{16}$')
    request_id: str = Field(pattern='^[A-Za-z0-9_.:-]{1,128}$')


class Turn(Submission):
    turn: dict[str, Any]
    regenerate: str | None = Field(None, min_length=1, max_length=48)


class AuthorPreview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    draft: AuthorDraft


class AuthorApply(Submission):
    draft: AuthorDraft
    approval: str = Field(pattern='^[0-9a-f]{64}$')
    confirmation: str | None = Field(None, max_length=256)


class AuthorConfirm(Submission, identity.Verification):
    draft: AuthorDraft
    approval: str = Field(pattern='^[0-9a-f]{64}$')


class Result(BaseModel):
    guide: dict[str, Any] | None = Field(None, exclude_if=lambda value: value is None)
    material: list[dict[str, Any]] | None = Field(None, exclude_if=lambda value: value is None)
    save: str
    branch: str
    node: int
    step: int
    version: str
    text: str
    rendered: str | None = None
    mode: Literal['full', 'turn', 'delta'] | None = None
    cursor: str | None = None
    narration_hint: str | None = Field(None, exclude_if=lambda value: value is None)
    building: dict[str, Any] | None = Field(None, exclude_if=lambda value: value is None)
    measurements: dict[str, Any] | None = Field(None, exclude_if=lambda value: value is None)
    simulation: dict[str, Any] | None = None
    evolution: dict[str, Any] | None = Field(None, exclude_if=lambda value: value is None)


class TurnResult(Result):
    outcomes: list[dict[str, Any]]
    evolution_report: dict[str, Any] | None = None


class VerifiedTurn(BaseModel):
    save: str
    branch: str
    node: int
    step: int
    version: str
    rendered: str


class AuthorResult(Result):
    model_config = ConfigDict(extra='allow')


class AuthorPreviewResult(AuthorResult):
    approval: str = Field(pattern='^[0-9a-f]{64}$')


class Inspection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    command: Literal[*QUERIES]
    args: list[str] = Field(default_factory=list, max_length=32)
    draft: dict[str, Any] | None = None
    structured: bool = False


class Output(BaseModel):
    text: str
    data: Any = None
    guide: dict[str, Any] | None = None


BRANCH = '/api/v1/saves/{name}/branches/{branch}'
DIST = ROOT / 'admin' / 'dist'
LOCAL = ('127.0.0.1', 'localhost', '::1')
FEATURES = frozenset({'public_edit', 'maintenance', 'export', 'workshop', 'assistant', 'execution'})


async def reject(request: Request, status: int, detail: str):
    # Closing with unread bytes can reset TCP before the client reads the error.
    # Discard small in-flight bodies without inviting or waiting on uploads.
    headers = request.headers
    length = headers.get('content-length', '')
    if ('expect' not in headers and 'transfer-encoding' not in headers
            and re.fullmatch('[0-9]{1,5}', length) and 0 < int(length) <= 65536):
        try:
            async with asyncio.timeout(0.25):
                while (await request.receive()).get('more_body', False):
                    pass
        except TimeoutError:
            pass
    return JSONResponse({'detail': detail}, status, headers={'Cache-Control': 'no-store'})


def api_namespace(app):
    """Reject unversioned paths before CORS preflight, authentication and SPA fallback."""
    async def dispatch(scope, receive, send):
        if scope['type'] == 'http':
            path = scope['path']
            if (path == '/api' or path.startswith('/api/')) and not path.startswith('/api/v1/'):
                response = await reject(Request(scope, receive), 404, 'API endpoint not found')
                return await response(scope, receive, send)
        await app(scope, receive, send)

    return dispatch


def compute_workers():
    value = os.getenv('STORY_COMPUTE_WORKERS')
    if value is None:
        return max(1, min(8, (os.process_cpu_count() or 1) - 1))
    if not value.isdecimal() or not 1 <= int(value) <= 32:
        raise ValueError('STORY_COMPUTE_WORKERS 必须是 1 到 32 的整数')
    return int(value)


def create_app(repository=None, *, accounts=None, features=None):
    if os.getenv('STORY_ADMIN_TOKEN'):
        raise ValueError('不再支持 STORY_ADMIN_TOKEN，请移除实例令牌并初始化账号')
    story.archive.creation_backend()  # Reject unsupported storage settings before opening accounts.
    blob_pool = blob_slots.HandlePool()
    owns_accounts = accounts is None
    accounts = accounts or Accounts.open()
    if features is None:
        features = os.getenv('STORY_FEATURES', '').split(',')
    features = frozenset(f.strip() for f in features if f.strip())
    if features - FEATURES:
        raise ValueError('未知的 STORY_FEATURES 配置')
    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            blob_pool.close()
            if owns_accounts:
                accounts.close()

    api = FastAPI(title='Story Engine Server', version='2.0.0', redirect_slashes=False, lifespan=lifespan)
    api.state.accounts = accounts
    api.state.rate = identity.RateLimit()
    api.include_router(identity.router(accounts, features), prefix='/api/v1')
    game = Gameplay(repository or SQLiteRepository())
    workers = compute_workers()
    capacity = RunVar[Scheduler]('story_compute')

    def scheduler():
        limiter = capacity.get(None)
        if limiter is None:
            limiter = Scheduler(workers)
            capacity.set(limiter)
        return limiter

    async def compute(func):
        storage = user_scope.current()

        def execute():
            storage.recheck()
            return func()

        return await scheduler().run(storage.user_id, execute)

    started = time.monotonic()
    subscribers = {}
    durations = deque(maxlen=1024)

    def authenticate(token, policy):
        p = accounts.authenticate(token)
        if not policy.permits(p):
            raise HTTPException(403, '没有此接口的访问权限')
        return user_scope.UserStorage(accounts, p, features, disk_check, blob_pool)

    def notify(request, storage, policy, response):
        if not 200 <= response.status_code < 300 or response.headers.get('Idempotency-Replayed') == 'true':
            return
        path = request.scope['path']
        auth_change = (path in ('/api/v1/auth/logout', '/api/v1/me/password')
                       or request.method == 'PATCH' and path.startswith('/api/v1/admin/users/'))
        public = getattr(request.state, 'public_change', False)
        for event, (uid, pending) in subscribers.items():
            if public:
                pending.add('public_resources_changed')
            elif policy.change and storage.user_id == uid:
                pending.add('changed')
            if auth_change or pending:
                event.set()

    @api.middleware('http')
    async def protect(request: Request, call_next):
        path = request.scope['path']
        if not path.startswith('/api/v1/'):
            return await call_next(request)
        policy = access.policy_for(request.method, path)
        if policy is None:
            if request.method not in ('GET', 'HEAD') and (allowed := access.methods_for(path)):
                response = await reject(request, 405, 'Method Not Allowed')
                response.headers['Allow'] = ', '.join(allowed)
                return response
            return await reject(request, 404, 'API endpoint not found')
        begin = time.monotonic()
        storage = None
        try:
            if policy is not access.PUBLIC:
                values = request.headers.getlist('authorization')
                if len(values) != 1 or not values[0].startswith('Bearer ') or not values[0][7:]:
                    return await reject(request, 401, '需要有效的访问令牌')
                storage = await to_thread.run_sync(authenticate, values[0][7:], policy)
            with user_scope.bind(storage) if storage else nullcontext():
                response = await call_next(request)
                if storage:
                    notify(request, storage, policy, response)
                    if (path not in ('/api/v1/auth/logout', '/api/v1/me/password')
                            and response.status_code < 400):
                        await to_thread.run_sync(storage.recheck)
        except (HTTPException, AccountError) as exc:
            return await reject(request, exc.status_code if isinstance(exc, HTTPException) else exc.status, exc.detail)
        response.headers['Cache-Control'] = 'no-store'
        durations.append((time.monotonic() - begin) * 1000)
        return response

    origins = [s.strip() for s in os.getenv('STORY_ALLOWED_ORIGINS', '').split(',') if s.strip()]
    if origins:
        if accounts.mode != 'multi' or any(not s.startswith('https://') or '*' in s for s in origins):
            raise ValueError('仅允许 multi 模式显式指定 HTTPS 来源')
        api.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'],
                           allow_headers=['Authorization', 'Content-Type', 'If-Match', 'Story-Guide'])
    api.add_middleware(api_namespace)

    @api.exception_handler(AccountError)
    async def account_error(request, exc):
        return JSONResponse({'detail': exc.detail}, exc.status)

    @api.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # Validation errors normally echo rejected inputs, including passwords and private drafts.
        return JSONResponse({'detail': '请求参数不符合接口约定'}, 422)

    @api.exception_handler(story.VersionConflict)
    async def conflict(request, exc):
        if isinstance(exc, story.StaleTurn):
            return JSONResponse({'detail': str(exc), 'code': 'version_conflict', 'written': False}, 409)
        return JSONResponse({'detail': str(exc)}, 409)

    @api.exception_handler(story.building.PreviewRequired)
    async def preview_required(request, exc):
        return JSONResponse({'detail': str(exc), 'code': 'preview_required', 'written': False}, 409)

    @api.exception_handler(FileNotFoundError)
    async def missing(request, exc):
        return JSONResponse({'detail': str(exc)}, 404)

    @api.exception_handler(OverflowError)
    @api.exception_handler(ValueError)
    async def invalid(request, exc):
        if request.headers.get('story-guide') == '1' and isinstance(exc, ValidationError):
            # Pydantic input, validator messages and arbitrary mapping keys may contain private data.
            first = exc.errors(include_input=False, include_context=False, include_url=False)[0]
            path = first['loc'][:1]
            field = path[0] if path and path[0] in ('input', 'narration', 'minutes', 'advance', 'actions') else None
            return JSONResponse({'detail': '请核对' + (field or '草稿') + '的格式和必填条件，修正后再预演。',
                                 'path': [field] if field else [], 'code': 'invalid_draft'}, 400)
        return JSONResponse({'detail': str(exc)}, 400)

    @api.get(BRANCH + '/context', response_model=Result, tags=['game'])
    def context(request: Request, name: str, branch: str, keywords: str = Query('', max_length=8192), regenerate: bool = False,
                mode: Literal['full', 'turn', 'delta'] | None = None, since: str | None = Query(None, max_length=128)):
        return game.context(name, branch, keywords, regenerate, mode, since,
                            guided=request.headers.get('story-guide') == '1')

    @api.get(BRANCH + '/guide', response_model=Result, response_model_exclude_none=True, tags=['game'])
    def guide(request: Request, name: str, branch: str, topic: str = Query('topics', pattern=r'^[a-z][a-z0-9_.-]{0,63}$')):
        if request.headers.get('story-guide') != '1':
            raise HTTPException(400, '请用 Story-Guide: 1 请求主持帮助')
        return game.guide(name, branch, topic)

    @api.post(BRANCH + '/turns', response_model=TurnResult, response_model_exclude_none=True,
              tags=['game'], responses={409: {'description': 'Conflict'}})
    async def commit(name: str, branch: str, body: Turn, response: Response):
        result, replay = await compute(lambda: game.commit(name, branch, **body.model_dump()))
        response.headers['Idempotency-Replayed'] = str(replay).lower()
        return result

    @api.post(BRANCH + '/turns/verify', response_model=VerifiedTurn, tags=['game'])
    def verify_turn(name: str, branch: str, body: Turn):
        return game.verify_turn(name, branch, **body.model_dump())

    @api.post(BRANCH + '/query', response_model=Output, response_model_exclude_unset=True, tags=['game'])
    async def query(request: Request, name: str, branch: str, body: Inspection):
        run = compute if body.command == 'graph' else to_thread.run_sync
        return await run(lambda: game.query(name, branch, **body.model_dump(),
                                            guided=request.headers.get('story-guide') == '1'))

    @api.get(BRANCH + '/studio', response_model=Studio, response_model_exclude_unset=True, tags=['studio'])
    def studio(name: str, branch: str, regenerate: bool = False):
        return game.studio(name, branch, regenerate)

    @api.get(BRANCH + '/studio/graph', response_model=StudioGraph, response_model_exclude_unset=True,
             tags=['studio'], responses={409: {'description': 'Conflict'}})
    async def studio_graph(name: str, branch: str, version: str = Query(pattern='^[0-9a-f]{16}$'),
                           regenerate: bool = False):
        return await compute(lambda: game.studio_graph(name, branch, version, regenerate))

    @api.get(BRANCH + '/studio/receipts/{request_id}', tags=['studio'])
    def receipt(name: str, branch: str, request_id: str):
        return game.receipt(name, branch, request_id)

    @api.post(BRANCH + '/studio/preview', response_model=PreviewResult, response_model_exclude_unset=True,
              tags=['studio'], responses={409: {'description': 'Conflict'}})
    async def preview(name: str, branch: str, body: Preview):
        return await compute(lambda: game.studio(name, branch, **body.model_dump()))

    @api.post(BRANCH + '/author/preview', response_model=AuthorPreviewResult,
              response_model_exclude_unset=True, tags=['author'])
    async def author_preview(name: str, branch: str, body: AuthorPreview):
        return await compute(lambda: game.author_read(name, branch, draft=body.draft.model_dump()))

    @api.post(BRANCH + '/author/confirm', tags=['author'])
    async def confirm(request: Request, name: str, branch: str, body: AuthorConfirm):
        await to_thread.run_sync(identity.verify, request, body)
        args = body.model_dump(exclude={'confirm', 'password'})
        token = await compute(lambda: game.author_apply(name, branch, confirm=True, **args))
        return {'confirmation': token}

    @api.get(BRANCH + '/author/history', response_model=AuthorResult,
             response_model_exclude_unset=True, tags=['author'])
    def author_history(name: str, branch: str, limit: int = Query(20, ge=1, le=100)):
        return game.author_read(name, branch, limit=limit)

    @api.post(BRANCH + '/author/apply', response_model=AuthorResult,
              response_model_exclude_unset=True, tags=['author'], responses={409: {'description': 'Conflict'}})
    async def author_apply(name: str, branch: str, body: AuthorApply, response: Response):
        result, replay = await compute(lambda: game.author_apply(name, branch, **body.model_dump()))
        response.headers['Idempotency-Replayed'] = str(replay).lower()
        return result

    @api.get('/api/v1/system/status', tags=['system'])
    async def status():
        samples = sorted(durations)
        return {'uptime_seconds': int(time.monotonic() - started), 'subscribers': len(subscribers),
                'samples': len(samples), 'p95_ms': round(samples[int(len(samples) * .95)], 2) if samples else None,
                'cache': {f.__name__: f.cache_info()._asdict() for f in (setting.story, setting.world, setting.library)}}

    async def subscription():
        with scheduler().subscribe(user_scope.current().user_id):
            yield

    @api.get('/api/v1/events', response_class=StreamingResponse, tags=['system'], dependencies=[Depends(subscription)])
    async def events():
        storage = user_scope.current()

        async def stream():
            signal = asyncio.Event()
            pending = {'ready'}
            subscribers[signal] = storage.user_id, pending
            try:
                while True:
                    await to_thread.run_sync(storage.recheck)
                    signal.clear()
                    if pending:
                        while pending:
                            yield 'data: {"type":"' + pending.pop() + '"}\n\n'
                    else:
                        yield ': keepalive\n\n'
                    wait = min(15, max(0, storage.principal.expires_at - time.time()))
                    if wait <= 0:
                        return
                    try:
                        await asyncio.wait_for(signal.wait(), timeout=wait)
                    except TimeoutError:
                        pass
            except AccountError:
                return
            finally:
                subscribers.pop(signal, None)
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'X-Accel-Buffering': 'no'})

    api.include_router(management, prefix='/api/v1', tags=['admin'])
    if 'export' in features:
        api.include_router(save_export_router(), prefix='/api/v1')
    if 'workshop' in features:
        api.include_router(workshop_router, prefix='/api/v1')
        api.include_router(trust_router, prefix='/api/v1')
    if 'assistant' in features or 'execution' in features:
        api.include_router(assistant_router, prefix='/api/v1')
    if 'execution' in features:
        api.include_router(execution_router, prefix='/api/v1')
    if 'maintenance' in features:
        api.include_router(maintenance_router, prefix='/api/v1')
    if (DIST / 'assets').is_dir():
        api.mount('/assets', StaticFiles(directory=DIST / 'assets'), name='assets')
    if (DIST / 'index.html').is_file():
        @api.get('/{path:path}', include_in_schema=False)
        def spa(path: str):
            if path == 'api' or path.startswith('api/'):
                raise HTTPException(404, 'API endpoint not found')
            return FileResponse(DIST / 'index.html')
    return api


def start():
    import uvicorn
    host = os.getenv('STORY_HOST', '127.0.0.1')
    port = int(os.getenv('STORY_PORT', '8765'))
    if host not in LOCAL:
        raise SystemExit('仅支持回环监听，远程访问请使用 multi 模式和本机 HTTPS 反向代理')
    uvicorn.run(create_app(), host=host, port=port, access_log=False, proxy_headers=False,
                workers=1, timeout_graceful_shutdown=3)
