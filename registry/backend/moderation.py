from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import StringConstraints
from sqlalchemy import select, update

from meanwhile.contracts.packaging import Version, release_digest

from . import policy, reviews
from .auth import Actor, Admin, Body, Name, reader
from .db import Audit, Blob, Dependency, Namespace, Release, Report, Submission
from .policy import is_visible
from .publishing import available, dependency_digests, facts, link, progress, publish
from .validation import lookup, pinned, sha

router = APIRouter(prefix='/v1')
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Fingerprint = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')]


@router.get('/reviews/key')
def public_key(request: Request):
    key, standard, ttl = reviews.signing()
    return {'site_id': request.app.state.db.site_id, 'key_id': reviews.key_id(key) if key else None,
            'policy': standard, 'ttl': ttl}


@router.get('/reviews', dependencies=[Depends(reader)])
def statements(request: Request, after: int = 0, release_digest: Fingerprint | None = None):
    query = select(reviews.Signed).where(reviews.Signed.id > after)
    if release_digest:
        query = query.where(reviews.Signed.envelope['statement']['subject']['release_digest'].as_string()
                            == release_digest)
    with request.app.state.db.session() as s:
        items = []
        for row in s.scalars(query.order_by(reviews.Signed.id).limit(50)):
            signer = row.envelope['statement']['key_id']
            revoked = s.get(reviews.Revoked, (row.fingerprint, signer))
            items.append({'id': row.id, 'fingerprint': row.fingerprint, 'envelope': row.envelope,
                          'revocation': revoked.envelope if revoked else None})
        return {'items': items}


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
        if not is_visible(s, row):
            raise HTTPException(404, '找不到版本')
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
        expired = select(Release, reviews.Evidence).join(reviews.Evidence).where(
            Release.status == 'published', reviews.invalid(), Release.id > after).order_by(Release.id).limit(20)
        return {'submissions': [{**progress(s, row), 'user': row.user} for row in s.scalars(submissions)],
                'rereviews': [{'release_id': row.id, 'release': row.document, 'fingerprint': e.fingerprint}
                              for row, e in s.execute(expired)],
                'reports': [{'report_id': r.id, 'reason': r.reason, 'created': r.created, 'user': r.user,
                                 'release': s.get(Release, r.release).public()} for r in s.scalars(reports)]}


@router.get('/moderation/submissions/{submission_id}')
def review(request: Request, actor: Admin, submission_id: int):
    with request.app.state.db.session() as s:
        row = s.get(Submission, submission_id)
        if not row or row.status != 'pending':
            raise HTTPException(404, '未找到待审核稿件')
        doc = row.receipt['release']
        return {**progress(s, row), 'user': row.user, 'raw': checked_blob(s, doc).decode()}


def checked_blob(s, doc):
    blob = s.get(Blob, doc['sha256'])
    if not blob or sha(blob.raw) != doc['sha256'] or len(blob.raw) != doc['size']:
        raise HTTPException(503, '待审稿件损坏')
    return blob.raw


@router.get('/moderation/rereviews/{release_id}')
def rereview(request: Request, actor: Admin, release_id: int):
    with request.app.state.db.session() as s:
        row = s.get(Release, release_id)
        if not row or row.status != 'published':
            raise HTTPException(404, '找不到可复审的发行物')
        evidence = s.get(reviews.Evidence, row.id)
        return {'release': row.document, 'raw': checked_blob(s, row.document).decode(),
                'fingerprint': evidence.fingerprint if evidence else None}


class Verdict(Body):
    action: Literal['approve', 'reject']
    submission_id: int
    reason: Reason = ''


class Withdraw(Complaint):
    action: Literal['withdraw']


class Revoke(Body):
    action: Literal['revoke']
    target: Fingerprint
    reason: Reason


class ImportRevocation(Body):
    action: Literal['import_revocation']
    envelope: dict
    reason: Reason


class Rereview(Complaint):
    action: Literal['rereview']
    target: Fingerprint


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
def decide(request: Request, actor: Admin, body: Verdict | Withdraw | Resolve | Revoke | Rereview | ImportRevocation):
    with request.app.state.db.session(write=True) as s:
        if isinstance(body, Verdict):
            row = s.get(Submission, body.submission_id)
            if not row or row.status != 'pending':
                raise HTTPException(409, '无此待审稿件或已经处理')
            doc = row.receipt['release']
            target = f'{row.id}:{link(doc)}'
            checked_blob(s, doc)
            reviews.checked(doc)
            if body.action == 'approve':
                if row.user != request.app.state.db.admin_id and s.get(Namespace, doc['namespace']).owner != row.user:
                    raise HTTPException(403, '上传空间归属已变更')
                targets = available(s, doc)
                if not publish(s, doc, targets, actor.user, reviewed=True, submission=row.id):
                    # Commit the denial audit without changing the pending submission.
                    return JSONResponse({'detail': 'publish_denied'}, 403)
                row.status = 'published'
            else:
                if not body.reason:
                    raise HTTPException(422, '驳回须注明原因')
                targets = {k: lookup(s, pin['namespace'], k, pin['version']) for k, pin in doc['requires'].items()}
                if not all(targets.values()) or release_digest(doc, dependency_digests(targets)) != doc['release_digest']:
                    raise HTTPException(503, '发行摘要不符')
                reviews.sign(s, doc, 'rejected', row.id)
                row.status = 'rejected'
            row.reason = body.reason
            result = progress(s, row)
            signed = s.scalar(select(reviews.Signed).filter_by(submission=row.id))
            if signed:
                result['site_review'] = signed.envelope
        elif isinstance(body, Revoke):
            target = body.target
            result = {'revocation': reviews.revoke(s, target)}
        elif isinstance(body, ImportRevocation):
            try:
                statement = reviews.verify(body.envelope)
            except ValueError:
                raise HTTPException(422, 'invalid_revocation') from None
            if statement['type'] != 'revocation' or statement['issuer'] != statement['key_id']:
                raise HTTPException(422, 'invalid_revocation')
            target = statement['target']
            reviews.remember(s, statement, body.envelope)
            result = {'status': 'recorded', 'target': target}
        elif isinstance(body, Rereview):
            release = find(s, body)
            evidence = s.get(reviews.Evidence, release.id)
            if release.status != 'published' or not evidence or evidence.fingerprint != body.target:
                raise HTTPException(409, '该版本已下架或审核依据已变更')
            if not s.scalar(select(reviews.Evidence.release).where(
                    reviews.Evidence.release == release.id, reviews.invalid())):
                raise HTTPException(409, '审核仍有效')
            doc = release.document
            target = link(doc)
            checked_blob(s, doc)
            targets = {k: pinned(s, k, pin) for k, pin in doc['requires'].items()}
            if release_digest(doc, dependency_digests(targets)) != doc['release_digest'] or doc['sha256'] != release.sha256:
                raise HTTPException(503, '发行摘要不符')
            reviews.checked(doc)
            snapshot = facts(doc, targets, reviewed=True, listed=True)
            if policy.decide(s, actor.user, 'publish', snapshot)['decision'] != 'allow':
                return JSONResponse({'detail': 'publish_denied'}, 403)
            replacement = reviews.sign(s, doc, 'approved', required=True)
            evidence.fingerprint, evidence.signer = replacement.fingerprint, replacement.signer
            evidence.expires, evidence.trust = replacement.expires, None
            s.flush()
            policy.impact(s, policy.current(s), actor.user)
            result = {'release': release.public(), 'fingerprint': replacement.fingerprint}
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
