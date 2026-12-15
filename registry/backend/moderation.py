from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import StringConstraints
from sqlalchemy import select, update

from .auth import Actor, Admin, Body, Name
from .db import Audit, Blob, Dependency, Release, Report, Submission
from .publishing import Version, available, link, progress, publish
from .validation import lookup

router = APIRouter(prefix='/v1')
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class Coordinate(Body):
    namespace: Name
    id: Name
    version: Version


class Complaint(Coordinate):
    reason: Reason


def find(s, body):
    row = lookup(s, body.namespace, body.id, body.version)
    if not row:
        raise HTTPException(404, '找不到版本')
    return row


@router.post('/reports')
def report(request: Request, actor: Actor, body: Complaint):
    with request.app.state.db.session(write=True) as s:
        row = find(s, body)
        item = Report(user=actor.user, release=row.id, reason=body.reason)
        s.add(item)
        s.flush()
        s.add(Audit(user=actor.user, action='report', target=f'{item.id}:{link(row.document)}'))
        return {'report_id': item.id, 'status': 'open'}


@router.get('/moderation/queue')
def queue(request: Request, actor: Admin, after: int = 0):
    with request.app.state.db.session() as s:
        submissions = select(Submission).filter_by(status='pending').where(
            Submission.id > after).order_by(Submission.id).limit(20)
        reports = select(Report).where(Report.open, Report.id > after).order_by(Report.id).limit(20)
        return {'submissions': [{**progress(s, row), 'user': row.user} for row in s.scalars(submissions)],
                'reports': [{'report_id': r.id, 'reason': r.reason, 'created': r.created, 'user': r.user,
                                 'release': s.get(Release, r.release).public()} for r in s.scalars(reports)]}


@router.get('/moderation/submissions/{submission_id}')
def review(request: Request, actor: Admin, submission_id: int):
    with request.app.state.db.session() as s:
        row = s.get(Submission, submission_id)
        if not row or row.status != 'pending':
            raise HTTPException(404, '未找到待审核稿件')
        doc = row.receipt['release']
        return {**progress(s, row), 'raw': s.get(Blob, doc['sha256']).raw.decode()}


class Verdict(Body):
    action: Literal['approve', 'reject']
    submission_id: int
    reason: Reason = ''


class Withdraw(Complaint):
    action: Literal['withdraw']


class Resolve(Body):
    action: Literal['resolve']
    report_id: int
    reason: Reason


def withdraw(s, row, reason):
    if row.status == 'withdrawn':
        raise HTTPException(409, '该版本已经下架')
    row.status, row.reason = 'withdrawn', reason
    affected = select(Dependency.source).where(Dependency.target == row.id).cte(recursive=True)
    affected = affected.union(select(Dependency.source).join(affected, Dependency.target == affected.c.source))
    s.execute(update(Release).where(Release.id.in_(select(affected.c.source)),
                                  Release.status == 'published').values(
        status='blocked', reason=f'依赖已下架：{row.namespace}/{row.name}@{row.version}：{reason}'
    ).execution_options(synchronize_session=False))
    return row.public()


@router.post('/moderation/decisions')
def decide(request: Request, actor: Admin, body: Verdict | Withdraw | Resolve):
    with request.app.state.db.session(write=True) as s:
        if isinstance(body, Verdict):
            row = s.get(Submission, body.submission_id)
            if not row or row.status != 'pending':
                raise HTTPException(409, '无此待审稿件或已经处理')
            doc = row.receipt['release']
            target = f'{row.id}:{link(doc)}'
            if body.action == 'approve':
                publish(s, doc, available(s, doc))
                row.status = 'published'
            else:
                if not body.reason:
                    raise HTTPException(422, '驳回须注明原因')
                row.status = 'rejected'
            row.reason = body.reason
            result = progress(s, row)
        elif isinstance(body, Withdraw):
            release = find(s, body)
            target = link(release.document)
            result = withdraw(s, release, body.reason)
        else:
            report = s.get(Report, body.report_id)
            if not report or not report.open:
                raise HTTPException(409, '无此举报或已经处理')
            target = str(report.id)
            report.open = False
            result = {'status': 'resolved'}
        s.add(Audit(user=actor.user, action=body.action, target=target, reason=body.reason))
        return result


@router.get('/moderation/audit')
def audit(request: Request, actor: Admin, before: int | None = None):
    query = select(Audit).order_by(Audit.id.desc()).limit(50)
    if before:
        query = query.where(Audit.id < before)
    with request.app.state.db.session() as s:
        return {'items': list(s.scalars(query))}
