"""Story Engine Server: one HTTP listener for gameplay and Admin."""

import asyncio
from collections import deque
import hmac
import os
import re
import time
from typing import Any, Literal

from anyio import CapacityLimiter, to_thread
from anyio.lowlevel import RunVar
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import ROOT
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
import story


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


class Result(BaseModel):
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


BRANCH = '/api/v1/saves/{name}/branches/{branch}'
DIST = ROOT / 'admin' / 'dist'
LOCAL = ('127.0.0.1', 'localhost', '::1')
DEV = ['http://127.0.0.1:5173', 'http://localhost:5173']
GAME = re.compile(r'/api/v1/saves/[^/]+/branches/[^/]+/(context|turns|query)')
AUTHOR = re.compile(r'/api/v1/saves/[^/]+/branches/[^/]+/author/(preview|apply|history)')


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
    return JSONResponse({'detail': detail}, status)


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


def create_app(repository=None):
    api = FastAPI(title='Story Engine Server', version='1.0.0')
    game = Gameplay(repository or SQLiteRepository())
    workers = compute_workers()
    # One queue per app and event loop, independent of FastAPI's default thread tokens.
    capacity = RunVar[CapacityLimiter]('story_compute')

    async def compute(func):
        limiter = capacity.get(None)
        if limiter is None:
            limiter = CapacityLimiter(workers)
            capacity.set(limiter)
        return await to_thread.run_sync(func, limiter=limiter)

    started = time.monotonic()
    subscribers = set()
    durations = deque(maxlen=1024)
    token = os.getenv('STORY_TOKEN', '')
    admin_token = os.getenv('STORY_ADMIN_TOKEN', token)
    author_token = os.getenv('STORY_AUTHOR_TOKEN', '')
    if token and not admin_token:
        raise ValueError('STORY_ADMIN_TOKEN 不能为空')

    @api.middleware('http')
    async def protect(request: Request, call_next):
        path = request.scope['path']
        if not path.startswith('/api/v1/'):
            return await call_next(request)
        if admin_token or author_token:
            auth = request.headers.get('authorization', '').encode()

            def matches(secret):
                return bool(secret) and hmac.compare_digest(auth, f'Bearer {secret}'.encode())

            gameplay, admin, author = matches(token), matches(admin_token), matches(author_token)
            if not (gameplay or admin or author):
                return await reject(request, 401, '需要有效的访问令牌')
            if route := AUTHOR.fullmatch(path):
                # Legacy admin fallback and shared secrets never grant author writes.
                if route[1] == 'apply' and gameplay:
                    return await reject(request, 403, '需要独立的创世或管理员令牌')
            elif not admin and not (gameplay and (GAME.fullmatch(path) or
                                                  (path == '/api/v1/saves' and request.method == 'GET'))):
                return await reject(request, 403, '没有此接口的访问权限')
        else:
            origin = request.headers.get('origin')
            if (request.url.hostname not in LOCAL or not request.client or request.client.host not in LOCAL
                    or (origin and origin not in DEV and origin != str(request.base_url).rstrip('/'))):
                return await reject(request, 403, '无令牌模式仅限本机访问')
        begin = time.monotonic()
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        durations.append((time.monotonic() - begin) * 1000)
        if (request.method in ('POST', 'PUT', 'DELETE') and 200 <= response.status_code < 300
                and not path.endswith(('/query', '/validate', '/simulate', '/author/preview', '/casting/preview',
                                       '/studio/preview', '/assist'))
                and response.headers.get('Idempotency-Replayed') != 'true'):
            for signal in subscribers:
                signal.set()
        return response

    api.add_middleware(CORSMiddleware, allow_origins=DEV, allow_methods=['*'], allow_headers=['*'])
    api.add_middleware(api_namespace)

    @api.exception_handler(story.VersionConflict)
    async def conflict(request, exc):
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
        return JSONResponse({'detail': str(exc)}, 400)

    @api.get(BRANCH + '/context', response_model=Result, tags=['game'])
    def context(name: str, branch: str, keywords: str = Query('', max_length=8192), regenerate: bool = False,
                mode: Literal['full', 'turn', 'delta'] | None = None, since: str | None = Query(None, max_length=128)):
        return game.context(name, branch, keywords, regenerate, mode, since)

    @api.post(BRANCH + '/turns', response_model=TurnResult, response_model_exclude_none=True,
              tags=['game'], responses={409: {'description': 'Conflict'}})
    async def commit(name: str, branch: str, body: Turn, response: Response):
        result, replay = await compute(lambda: game.commit(name, branch, **body.model_dump()))
        response.headers['Idempotency-Replayed'] = str(replay).lower()
        return result

    @api.post(BRANCH + '/query', response_model=Output, response_model_exclude_unset=True, tags=['game'])
    async def query(name: str, branch: str, body: Inspection):
        run = compute if body.command == 'graph' else to_thread.run_sync
        return await run(lambda: game.query(name, branch, **body.model_dump()))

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

    @api.get('/api/v1/events', response_class=StreamingResponse, tags=['system'])
    async def events():
        async def stream():
            signal = asyncio.Event()
            subscribers.add(signal)
            try:
                yield 'data: {"type":"ready"}\n\n'
                while True:
                    try:
                        await asyncio.wait_for(signal.wait(), timeout=15)
                    except TimeoutError:
                        yield ': keepalive\n\n'
                    else:
                        signal.clear()
                        yield 'data: {"type":"changed"}\n\n'
            finally:
                subscribers.discard(signal)
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'X-Accel-Buffering': 'no'})

    api.include_router(management, prefix='/api/v1', tags=['admin'])
    api.include_router(save_export_router(), prefix='/api/v1')
    api.include_router(workshop_router, prefix='/api/v1')
    api.include_router(trust_router, prefix='/api/v1')
    api.include_router(assistant_router, prefix='/api/v1')
    api.include_router(execution_router, prefix='/api/v1')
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


app = create_app()


def start():
    import uvicorn
    host = os.getenv('STORY_HOST', '127.0.0.1')
    port = int(os.getenv('STORY_PORT', '8765'))
    if host not in LOCAL and not (os.getenv('STORY_ADMIN_TOKEN') or os.getenv('STORY_TOKEN')):
        raise SystemExit('非本机监听必须配置令牌，请在 HTTPS 反向代理后部署')
    uvicorn.run(app, host=host, port=port, access_log=False, workers=1, timeout_graceful_shutdown=3)
