"""Local policy administration and decisions. Policy never grants host permissions."""
import json
import os
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import and_, select

from meanwhile.contracts import packaging as attest

from . import policy_ir as ir
from . import reviews
from .auth import Admin
from .db import Audit, Dependency, Policy, Release

router = APIRouter(prefix='/v1/admin/policy')


def current(s):
    if 'policy' not in s.info:
        policy = s.scalar(select(Policy).order_by(Policy.revision.desc()).limit(1))
        try:
            ir.check(policy is not None, 'missing policy')
            ir.validate(policy.document)
            ir.check(ir.digest(policy.document) == policy.digest, 'digest mismatch')
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(503, 'policy_unavailable') from None
        s.info['policy'] = policy
    return s.info['policy']


def trusted(doc):
    """The site pins the exact authority head out of band, never on first upload."""
    try:
        pins = json.loads(os.environ.get('REGISTRY_TRUSTED_ISSUERS') or '{}', object_pairs_hook=unique)
        ir.check(type(pins) is dict, 'invalid issuer pins')
        if doc['package_id'] not in pins:
            return False
        pin = pins[doc['package_id']]
        ir.exact(pin, {'issuer', 'history'})
        issuer, history = pin['issuer'], pin['history']
        ir.check(type(history) is list and len(history) <= 128, 'invalid issuer history')
        state = attest.authority(issuer, history)
    except (ValueError, TypeError, RecursionError, KeyError):
        raise HTTPException(503, 'issuer_trust_unavailable') from None
    pairs = reviews.checked(doc)
    included = [e for e, a in pairs if a['issuer'] == issuer and 'sequence' in a]
    if history[:len(included)] != included:
        return False
    now = int(time.time())
    revoked = {a['target'] for _, a in pairs if a['type'] == 'revocation' and a['issuer'] == issuer
               and a['key_id'] == state.master}
    return any(a['type'] == 'release' and a['issuer'] == issuer and state.authorized(a, now)
               and a['issued_at'] <= now and (a['expires_at'] is None or a['expires_at'] > now)
               and attest.fingerprint(envelope) not in state.revoked | revoked for envelope, a in pairs)


def signed_scope(s):
    if 'signed_scope' not in s.info:
        policy = current(s)
        allowed = None
        if any('publish' in r['actions'] and b'"signature.trusted"' in ir.canonical(r['when'])
               for r in policy.document['rules']):
            allowed = set()
            impact(s, policy, allowed=allowed)
        s.info['signed_scope'] = allowed
    return s.info['signed_scope']


def visible(s):
    scope = signed_scope(s)
    return and_(Release.status == 'published', Release.public_revision == current(s).revision,
                Release.id.not_in(reviews.blocked()), True if scope is None else Release.id.in_(scope))


def is_visible(s, row):
    scope = signed_scope(s)
    return (row.status == 'published' and row.public_revision == current(s).revision
            and (scope is None or row.id in scope) and not reviews.unavailable(s, row.id))


def release_facts(doc, reviewed, dependencies_approved, listed):
    return {'package.id': doc['package_id'], 'package.version': doc['version'],
            'release.digest': doc['release_digest'], 'release.bytes': doc['size'],
            'review.accepted': reviewed, 'dependencies.approved': dependencies_approved,
            'site.listed': listed, 'signature.trusted': trusted(doc)}


def record(s, user, policy, action, facts, result):
    detail = {'revision': policy.revision, 'policy': policy.digest, 'facts': ir.digest(facts), **result}
    if action in ir.SYNC:
        detail['peer'] = facts['peer.id']
    s.add(Audit(user=user, action='policy_' + action, target=facts['release.digest'],
                reason=ir.canonical(detail).decode()))


def decide(s, user, action, facts):
    policy = current(s)
    result = ir.evaluate(policy.document, action, facts)
    record(s, user, policy, action, facts, result)
    return result


def impact(s, candidate, user=None, subject=None, allowed=None):
    # Releases can only pin already published releases. Ascending id is a topological order.
    targets = {}
    for source, target in s.execute(select(Dependency.source, Dependency.target)):
        targets.setdefault(source, set()).add(target)
    if allowed is None:
        allowed = set()
    invalid = set(s.scalars(select(reviews.Evidence.release).where(reviews.invalid())))
    blocked = reviews.blocked_ids(s)
    result = {'gained': 0, 'lost': 0, 'examples': []}
    rows = select(Release).where(Release.status == 'published').order_by(Release.id)
    for row in s.scalars(rows.execution_options(yield_per=100)):
        deps = targets.get(row.id, set())
        facts = release_facts(row.document, row.reviewed and row.id not in invalid,
                              row.dependencies_approved and not deps.intersection(blocked), True)
        decision = ir.evaluate(candidate.document, 'publish', facts)
        if row.id in invalid:
            decision.update(decision='deny', reason='review_invalid')
        elif not deps <= allowed:
            decision.update(decision='deny', reason='dependency_unavailable')
        after = decision['decision'] == 'allow'
        if after:
            allowed.add(row.id)
        before = row.public_revision == current(s).revision and row.id not in blocked
        if subject == (row.namespace, row.name, row.version):
            result['subject'] = {'facts': facts, 'before': before, 'after': after, **decision}
        if before != after:
            result['gained' if after else 'lost'] += 1
            if len(result['examples']) < 10:
                result['examples'].append({'facts': facts, 'before': before, 'after': after, **decision})
        if user is not None:
            row.public_revision = candidate.revision if after else None
            record(s, user, candidate, 'publish', facts, decision)
    if subject and 'subject' not in result:
        raise HTTPException(404, '没有该已上架版本')
    return result


def unique(pairs):
    obj = dict(pairs)
    ir.check(len(obj) == len(pairs), 'JSON 含重复键')
    return obj


async def read_body(request: Request, actor: Admin):
    # FastAPI's normal JSON body parsing silently keeps the last duplicate key.
    try:
        body = json.loads((await request.body()).decode(), object_pairs_hook=unique)
        ir.check(type(body) is dict, '请求须为对象')
        ir.canonical(body)
        if 'policy' in body:
            ir.validate(body['policy'])
        return body
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise HTTPException(422, '无效策略请求：' + str(exc)[:150]) from None


Payload = Annotated[dict, Depends(read_body)]


def describe(policy):
    return {'revision': policy.revision, 'digest': policy.digest, 'policy': policy.document}


@router.get('')
def settings(request: Request, actor: Admin):
    with request.app.state.db.session() as s:
        return describe(current(s))


@router.post('/preview')
def preview(request: Request, body: Payload):
    subject = None
    if 'release' in body:
        value = body['release']
        if (body.keys() - {'policy', 'release'} or type(value) is not dict
                or value.keys() != {'namespace', 'id', 'version'} or not all(type(v) is str for v in value.values())):
            raise HTTPException(422, 'release 须指定 namespace、id、version，不允许覆盖事实')
        subject = (value['namespace'], value['id'], value['version'])
    elif not body or body.keys() - {'policy', 'action', 'facts'} or ('action' in body) != ('facts' in body):
        raise HTTPException(422, '请提供 policy 或成对的 action、facts')
    with request.app.state.db.session() as s:
        old = current(s)
        doc = body.get('policy', old.document)
        result = {'revision': old.revision, 'digest': ir.digest(doc)}
        if 'action' in body:
            action, facts = body['action'], body['facts']
            try:
                ir.validate_facts(action, facts)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            result.update(action=action, facts=facts, previous=ir.evaluate(old.document, action, facts),
                          **ir.evaluate(doc, action, facts))
        if 'policy' in body or subject:
            result['impact'] = impact(s, Policy(document=doc), subject=subject)
            if subject:
                result.update(action='publish', **result['impact'].pop('subject'))
        return result


@router.put('')
def activate(request: Request, actor: Admin, body: Payload):
    if body.keys() != {'expected_revision', 'policy'} or type(body['expected_revision']) is not int:
        raise HTTPException(422, '须提供 expected_revision 和 policy')
    with request.app.state.db.session(write=True) as s:
        old = current(s)
        if body['expected_revision'] != old.revision:
            raise HTTPException(409, '策略已变更，请重新预演')
        doc = body['policy']
        new = Policy(revision=old.revision + 1, document=doc, digest=ir.digest(doc))
        s.add(new)
        s.flush()
        changes = impact(s, new, actor.user)
        s.add(Audit(user=actor.user, action='policy_activate', target=new.digest, reason=str(new.revision)))
        return {**describe(new), 'impact': changes}
