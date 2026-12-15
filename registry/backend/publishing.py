import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import Field, StringConstraints, field_validator
from sqlalchemy import select

from .auth import Actor, Body, Name, identify
from .db import Audit, Blob, Dependency, Namespace, Package, Release, Submission, now
from .validation import check_size, closure, lookup, pinned, sha, validate

router = APIRouter(prefix='/v1')
Version = Annotated[str, StringConstraints(pattern=r'^(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}$', max_length=64)]
Rating = Literal['general', 'teen', 'mature']


class Pin(Body):
    namespace: Name
    version: Version
    sha256: str = Field(pattern='^[0-9a-f]{64}$')


class Source(Body):
    raw: str
    namespace: Name


class Draft(Source):
    request_id: str
    kind: Literal['package', 'bundle'] = 'package'
    license: str = Field(min_length=1, max_length=128)
    rating: Rating
    description: str = Field(max_length=4000)
    requires: dict[Name, Pin] = Field(max_length=63)

    @field_validator('request_id')
    @classmethod
    def canonical(cls, value):
        return str(UUID(value))

    @field_validator('license')
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError('须填写许可')
        return value


def link(doc):
    return f'/v1/packages/{doc["namespace"]}/{doc["id"]}/versions/{doc["version"]}'


def coordinate(doc):
    return doc['namespace'], doc['id'], doc['version']


def available(s, doc):
    if lookup(s, *coordinate(doc)):
        raise HTTPException(409, '版本已占用，不能覆盖或复用')
    return [pinned(s, key, pin).id for key, pin in doc['requires'].items()]


def publish(s, doc, targets):
    namespace, name, version = coordinate(doc)
    if not s.get(Package, (namespace, name)):
        s.add(Package(namespace=namespace, name=name))
        s.flush()
    search = [namespace, name, doc['title'], doc['description'], *doc['tags'], *doc['names']]
    row = Release(namespace=namespace, name=name, version=version, sha256=doc['sha256'],
                  document={**{k: v for k, v in doc.items() if k != 'names'}, 'published_at': now()},
                  status='published',
                  search='\n'.join(search).casefold(), tags='\n' + '\n'.join(doc['tags']).casefold() + '\n')
    s.add(row)
    s.flush()
    s.add_all(Dependency(source=row.id, target=target) for target in targets)
    return row.public()


def previous(s, user, request_id):
    return s.scalar(select(Submission).filter_by(user=user, request_id=request_id))


def replay(row, fingerprint):
    if row.fingerprint != fingerprint:
        raise HTTPException(409, '同一 request_id 不能更换内容')
    return JSONResponse(row.receipt, status_code=row.code)


@router.post('/submissions/inspect')
def inspect(body: Source, actor: Actor):
    actor.publish(body.namespace)
    check_size(body.raw)
    return validate(raw=body.raw)


def prepare(db, body):
    check_size(body.raw)
    raw = body.raw.encode()
    meta = body.model_dump(exclude={'request_id', 'raw'})
    with db.session() as s:
        dependencies = closure(s, meta['requires'], len(raw))
    result = validate(raw=body.raw, requires=meta['requires'], dependencies=dependencies, kind=body.kind)
    return {'format': 'workshop.release/1', 'size': len(raw), 'sha256': sha(raw), **meta, **result}


@router.post('/submissions')
def submit(request: Request, body: Draft, actor: Actor):
    actor.publish(body.namespace)
    state = request.app.state
    # Preserve idempotency for uploads received before kind was introduced.
    payload = body.model_dump(exclude={'kind'} if body.kind == 'package' else set())
    fingerprint = sha(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode())
    with state.db.session() as s:
        if old := previous(s, actor.user, body.request_id):
            return replay(old, fingerprint)
    failure = None
    try:
        doc = prepare(state.db, body)
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise
        failure = exc

    with state.db.session(write=True) as s:
        actor = identify(request, s)
        actor.publish(body.namespace)
        if old := previous(s, actor.user, body.request_id):
            return replay(old, fingerprint)
        if not failure:
            try:
                targets = available(s, doc)
            except HTTPException as exc:
                failure = exc
        row = Submission(user=actor.user, request_id=body.request_id, fingerprint=fingerprint,
                         status='invalid' if failure else ('pending' if state.review else 'published'),
                         receipt={}, code=failure.status_code if failure else 200)
        s.add(row)
        s.flush()
        receipt = {'request_id': body.request_id, 'submission_id': row.id, 'status': row.status}
        if failure:
            receipt['detail'] = row.reason = failure.detail
        else:
            if not s.get(Namespace, body.namespace):  # Only admin may post into an unassigned space.
                s.add(Namespace(name=body.namespace, owner=actor.user))
            if not s.get(Blob, doc['sha256']):
                s.add(Blob(sha256=doc['sha256'], raw=body.raw.encode()))
            s.flush()
            receipt['release'] = doc if state.review else publish(s, doc, targets)
            receipt['url'] = link(doc)
            s.add(Audit(user=actor.user, action=row.status, target=link(doc)))
        row.receipt = receipt
        return replay(row, fingerprint)


def progress(s, row):
    result = {**row.receipt, 'status': row.status, 'reason': row.reason, 'created': row.created}
    if row.status == 'published':
        release = lookup(s, *coordinate(result['release']))
        result.update(release=release.public(), status=release.status, reason=release.reason)
    return result


@router.get('/submissions/{request_id}')
def status(request: Request, actor: Actor, request_id: UUID):
    with request.app.state.db.session() as s:
        row = previous(s, actor.user, str(request_id))
        if not row or actor.scope == 'read':
            raise HTTPException(404, '未找到提交')
        return progress(s, row)


@router.get('/submissions')
def mine(request: Request, actor: Actor, before: int | None = None):
    if actor.scope == 'read':
        raise HTTPException(403, '无发布权限')
    query = select(Submission).filter_by(user=actor.user).order_by(Submission.id.desc()).limit(20)
    if before:
        query = query.where(Submission.id < before)
    with request.app.state.db.session() as s:
        return {'items': [progress(s, row) for row in s.scalars(query)]}
