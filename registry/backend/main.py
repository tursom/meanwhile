import os
import re
import time
from collections import Counter
from contextlib import asynccontextmanager
from heapq import nlargest
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select

from . import (
    accounts,
    auth,
    community,
    moderation,
    policy,
    publishing,
    sync,
    sync_protocol,
)
from .auth import Name, reader
from .db import Blob, Database, Release
from .publishing import Rating, Version
from .validation import lookup, sha

ROOT = Path(__file__).resolve().parents[1]
PATH = '/v1/packages/{namespace}/{id}/versions/{version}'


def flag(name):
    value = os.getenv(name, 'false').lower()
    if value not in ('1', 'true', 'yes', '0', 'false', 'no'):
        raise ValueError(f'{name} must be a boolean')
    return value in ('1', 'true', 'yes')


@asynccontextmanager
async def lifespan(app):
    state = app.state
    state.admin_hash = sha(os.getenv('REGISTRY_ADMIN_TOKEN', '').encode()) if os.getenv('REGISTRY_ADMIN_TOKEN') else None
    state.review = flag('REGISTRY_REQUIRE_REVIEW')
    state.private = flag('REGISTRY_PRIVATE')
    accounts.configure(app)
    state.db = Database(os.getenv('REGISTRY_DATABASE_URL', f'sqlite:///{ROOT}/registry.sqlite3'))
    state.db.initialize()
    state.minute, state.counts = None, Counter()
    try:
        sync_protocol.configure(state)
        yield
    finally:
        state.db.engine.dispose()


app = FastAPI(title='Meanwhile Workshop', lifespan=lifespan, docs_url=None, redoc_url=None)
app.include_router(auth.router)
app.include_router(accounts.router)
app.include_router(policy.router)
app.include_router(sync.router)
app.include_router(community.router)
app.include_router(publishing.router)
app.include_router(moderation.router)


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    # Never echo credentials or the entire upload in validation errors.
    first = exc.errors()[0]
    detail = '.'.join(map(str, first['loc']))[:150] + ': ' + first['msg'][:250]
    return JSONResponse({'detail': detail.encode(errors='replace').decode()}, 422)


@app.middleware('http')
async def guard(request: Request, call_next):
    state = request.app.state
    minute = int(time.monotonic() / 60)
    if state.minute != minute:
        state.minute = minute
        state.counts.clear()
    write = request.method not in ('GET', 'HEAD')
    key = (request.client.host if request.client else '', write)
    state.counts[key] += 1
    if state.counts[key] > (90 if write else 900):
        return JSONResponse({'detail': '请求过于频繁'}, 429, headers={'Retry-After': '60'})
    if request.method in ('POST', 'PUT', 'PATCH'):
        if request.headers.get('content-type', '').partition(';')[0].lower() != 'application/json':
            return JSONResponse({'detail': '只接受 JSON'}, 415)
        # Even when every character is JSON-escaped, allow 2 MiB decoded + metadata.
        limit = 13 << 20 if request.url.path.startswith('/v1/submissions') else 64 << 10
        if request.url.path.startswith('/v1/admin/sync/'):
            limit = 15 << 20 if request.url.path == '/v1/admin/sync/import' else 1 << 20
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                return JSONResponse({'detail': '请求体过大'}, 413)
            data.extend(chunk)
        request._body = bytes(data)
        del data
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['Content-Security-Policy'] = ("default-src 'self'; object-src 'none'; "
                                                  "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    if request.url.path.startswith('/v1/'):
        response.headers['Cache-Control'] = 'private, no-store'
    return response


@app.get('/v1/info')
def info(request: Request):
    state = request.app.state
    return {'site_id': state.db.site_id, 'protocol': 'workshop.release/1',
            'require_review': state.review, 'private': state.private}


def version_page(session, query, limit, cursor):
    # Version components need not fit in a database integer. Stream just the
    # matching package's keys, then fetch documents for the requested page.
    def key(version):
        return tuple(map(int, version.split('.')))

    versions = query.with_only_columns(Release.id, Release.version)
    after = None
    if cursor:
        value = session.execute(versions.where(Release.id == int(cursor))).one_or_none()
        if not value:
            raise HTTPException(400, '版本游标已失效')
        after = key(value.version)
    keys = ((key(v), i) for i, v in session.execute(versions.execution_options(yield_per=128)))
    batch = nlargest(limit + 1, (item for item in keys if not after or item[0] < after))
    ids = [i for _, i in batch[:limit]]
    found = {row.id: row.public() for row in session.scalars(query.where(Release.id.in_(ids)))}
    return {'items': [found[i] for i in ids if i in found], 'next_cursor': str(ids[-1]) if len(batch) > limit else None}


@app.get('/v1/packages', dependencies=[Depends(reader)])
def packages(request: Request, q: str = Query('', max_length=160), tag: str = Query('', max_length=48),
             namespace: Name | None = None, id: Name | None = None, version: Version | None = None,
             kind: Literal['package', 'bundle'] | None = None, sort: Literal['recent', 'version'] = 'recent',
             rating: Rating | None = None, cursor: str = '', limit: int = Query(20, ge=1, le=50)):
    query = select(Release)
    if cursor:
        if not re.fullmatch('[1-9][0-9]{0,9}', cursor) or int(cursor) > 2147483647:
            raise HTTPException(400, '无效游标')
        if sort == 'recent':
            query = query.where(Release.id < int(cursor))
    for key, value in ((Release.namespace, namespace), (Release.name, id), (Release.version, version)):
        if value:
            query = query.where(key == value)
    if '\x00' in q + tag or '\n' in tag:
        raise HTTPException(400, '无效搜索词')
    if q.strip():
        query = query.where(Release.search.contains(q.strip().casefold(), autoescape=True))
    if tag:
        query = query.where(Release.tags.contains('\n' + tag.casefold() + '\n', autoescape=True))
    if rating:
        query = query.where(Release.document['rating'].as_string() == rating)
    if kind:
        query = query.where(func.coalesce(Release.document['kind'].as_string(), 'package') == kind)
    with request.app.state.db.session() as s:
        query = query.where(policy.visible(s))
        if sort == 'version':
            if not namespace or not id:
                raise HTTPException(400, '版本排序需要指定作者与包名')
            return version_page(s, query, limit, cursor)
        rows = list(s.scalars(query.order_by(Release.id.desc()).limit(limit + 1)))
        return {'items': [row.public() for row in rows[:limit]],
                'next_cursor': str(rows[limit - 1].id) if len(rows) > limit else None}


@app.get(PATH, dependencies=[Depends(reader)])
def release(request: Request, namespace: Name, id: Name, version: Version):
    with request.app.state.db.session() as s:
        row = lookup(s, namespace, id, version)
        if not row:
            raise HTTPException(404, '版本不存在')
        if row.status != 'published':
            return {'status': row.status, 'reason': row.reason, 'installable': False}
        if not policy.is_visible(s, row):
            raise HTTPException(404, '版本不存在')
        return row.public()


@app.get(PATH + '/manifest', dependencies=[Depends(reader)])
def download(request: Request, namespace: Name, id: Name, version: Version):
    with request.app.state.db.session(write=True) as s:
        row = lookup(s, namespace, id, version)
        if not row:
            raise HTTPException(404, '版本不存在')
        if row.status != 'published':
            raise HTTPException(410, row.reason)
        if not policy.is_visible(s, row):
            raise HTTPException(404, '版本不存在')
        raw = s.get(Blob, row.sha256).raw
        if sha(raw) != row.sha256:
            raise HTTPException(503, '站内原文损坏')
        community.record_download(s, row)
        return Response(raw, media_type='application/yaml', headers={
            'ETag': f'"{row.sha256}"', 'Content-Disposition': 'attachment; filename="package.yaml"'})


app.mount('/', StaticFiles(directory=ROOT / 'frontend', html=True), name='frontend')
