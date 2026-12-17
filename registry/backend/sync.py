"""Explicit admin relay: authenticated metadata first, then one verified release at a time."""
import os
import time
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import select

from meanwhile.contracts.packaging import RELEASE_FORMAT, release_digest

from . import policy, publishing, reviews
from . import policy_ir as ir
from .auth import Admin
from .db import Audit, Blob, Namespace, Release, Submission
from .sync_protocol import (
    META,
    Confirmation,
    Delivery,
    Intent,
    Item,
    Offer,
    Route,
    Ticket,
)
from .validation import MAX_PACKAGES, lookup, pinned, sha

router = APIRouter(prefix='/v1/admin/sync')
STALE = 'sync_plan_changed'
COPY = {'publish', 'review'}


def revision(s):
    current = policy.current(s)
    issuer_pins = sha(os.environ.get('REGISTRY_TRUSTED_ISSUERS', '').encode())
    return current.revision, current.digest, sorted(reviews.trust_rules()), issuer_pins


def evaluate(s, action, facts, user=None):
    result = (policy.decide(s, user, action, facts) if user is not None else
              ir.evaluate(policy.current(s).document, action, facts))
    return {'facts': facts, **result}


def make_intent(s, state, route, peer):
    snapshot = peer.sign('settings', revision(s), state.review, peer.namespace, peer.trusted)
    return Intent(route=route, snapshot=snapshot, mac=peer.sign('intent', route.model_dump(), snapshot))


@router.post('/intent')
def intent(request: Request, actor: Admin, body: Route):
    state = request.app.state
    peer = body.peer(state, outbound=False)
    with state.db.session() as s:
        space = s.get(Namespace, peer.namespace)
        if space and space.owner != state.db.admin_id:
            raise HTTPException(403, 'sync_namespace_taken')
        return make_intent(s, state, body, peer)


def metadata(doc):
    return {key: doc[key] for key in META if key in doc}


def outbound(s, state, intent, user=None):
    route = intent.route
    peer = route.peer(state, outbound=True)
    peer.verify(intent.mac, 'intent', route.model_dump(), intent.snapshot)
    root = lookup(s, route.namespace, route.id, route.version)
    items, decisions, seen = [], [], {}

    def visit(row):
        if not row or not policy.is_visible(s, row):
            raise HTTPException(404, 'sync_not_public')
        if row.name in seen:
            if seen[row.name] != row.id:
                raise HTTPException(409, 'sync_dependency_conflict')
            return
        if len(seen) >= MAX_PACKAGES:
            raise HTTPException(422, 'sync_invalid_closure')
        seen[row.name] = row.id
        doc = row.document
        targets = {k: pinned(s, k, pin) for k, pin in sorted(doc['requires'].items())}
        for child in targets.values():
            visit(child)
        children = publishing.dependency_digests(targets)
        if (doc['format'] != RELEASE_FORMAT or release_digest(doc, children) != doc['release_digest']
                or row.sha256 != doc['sha256']):
            raise HTTPException(503, 'sync_invalid_release')
        facts = publishing.facts(doc, targets, reviewed=row.reviewed, listed=True)
        if evaluate(s, 'publish', facts)['decision'] != 'allow':
            raise HTTPException(404, 'sync_not_public')
        facts.update({'peer.id': route.target, 'peer.trusted': peer.trusted})
        decisions.append(evaluate(s, 'sync_out', facts, user))
        items.append(Item(namespace=row.namespace, id=row.name, version=row.version, package_id=doc['package_id'],
                          size=doc['size'], sha256=row.sha256, release_digest=doc['release_digest'],
                          requires=children,
                          attestations=doc.get('attestations', []), metadata=ir.digest(metadata(doc))))

    visit(root)
    snapshot = ir.digest([revision(s), decisions])
    mac = peer.sign('offer', intent.model_dump(), [i.model_dump() for i in items], snapshot)
    offer = Offer(intent=intent, items=items, snapshot=snapshot, mac=mac)
    offer.check_graph()
    if len(ir.canonical(offer.model_dump())) > 960 << 10:
        raise HTTPException(413, 'sync_metadata_limit')
    return offer, decisions


@router.post('/offer')
def offer(request: Request, actor: Admin, body: Intent):
    state = request.app.state
    with state.db.session() as s:
        result, decisions = outbound(s, state, body)
        allowed = all(d['decision'] == 'allow' for d in decisions)
        return {'offer': result if allowed else None, 'revision': revision(s)[0], 'sync_out': decisions}


@router.post('/export')
def export(request: Request, actor: Admin, body: Ticket):
    state = request.app.state
    route = body.offer.intent.route
    peer = route.peer(state, outbound=True)
    body.verify(peer)
    with state.db.session(write=True) as s:
        current, decisions = outbound(s, state, body.offer.intent, actor.user)
        if current != body.offer or any(d['decision'] != 'allow' for d in decisions):
            return JSONResponse({'detail': STALE}, 409)
        item = current.items[body.index]
        row = lookup(s, item.namespace, item.id, item.version)
        blob = s.get(Blob, item.sha256)
        if not blob or len(blob.raw) != item.size or sha(blob.raw) != item.sha256:
            raise HTTPException(503, 'sync_corrupt_blob')
        route.peer(state, outbound=True)
        issued = int(time.time())
        s.add(Audit(user=actor.user, action='sync_export', target=item.release_digest, reason=route.target))
        return {'raw': blob.raw.decode(), 'metadata': metadata(row.document), 'issued': issued,
                'proof': peer.sign('export', body.grant, issued)}


def inbound(s, state, offer):
    route = offer.intent.route
    peer = route.peer(state, outbound=False)
    peer.verify(offer.mac, 'offer', offer.intent.model_dump(), [i.model_dump() for i in offer.items], offer.snapshot)
    offer.check_graph()
    if make_intent(s, state, route, peer) != offer.intent:
        raise HTTPException(409, STALE)
    space = s.get(Namespace, peer.namespace)
    if space and space.owner != state.db.admin_id:
        raise HTTPException(403, 'sync_namespace_taken')
    return peer


def inventory(s, item, namespace):
    # Never work around a takedown or a previous refusal by changing mirror coordinates.
    doc = Release.document
    same = select(Release).where(doc['package_id'].as_string() == item.package_id,
                                 Release.version == item.version).order_by(Release.id)
    row = s.scalar(same.where(policy.visible(s), doc['release_digest'].as_string() == item.release_digest).limit(1))
    if row:
        if row.name != item.id or row.sha256 != item.sha256:
            raise HTTPException(409, 'sync_identity_mismatch')
        return 'present', row
    if s.scalar(same.limit(1)) or lookup(s, namespace, item.id, item.version):
        return 'conflict', None
    pending = Submission.receipt['release']
    query = select(Submission).where(Submission.status.in_(['pending', 'rejected']),
                                     pending['package_id'].as_string() == item.package_id,
                                     pending['version'].as_string() == item.version)
    for candidate in s.scalars(query):
        if candidate.receipt['release']['release_digest'] == item.release_digest:
            return candidate.status, None
        if candidate.status == 'pending':
            return 'conflict', None
    return None, None


def plan(s, state, offer, user=None):
    peer = inbound(s, state, offer)
    entries = {}
    for item in offer.items:
        status, row = inventory(s, item, peer.namespace)
        deps = {k: entries[k] for k in item.requires}
        pins = {k: dep['pin'] for k, dep in deps.items()}
        approved = all(dep['approved'] for dep in deps.values())
        doc = item.model_dump()
        reviews.checked(doc)
        evidence = reviews.external(doc, s)
        facts = policy.release_facts(doc, bool(evidence), approved, False)
        facts.update({'peer.id': offer.intent.route.source, 'peer.trusted': peer.trusted})
        decision = evaluate(s, 'sync_in', facts, user)
        public = evaluate(s, 'publish', policy.release_facts(doc, bool(evidence), approved, True))
        if not status:
            if decision['decision'] == 'deny':
                status = 'denied'
            elif any(dep['status'] not in ('present', 'publish') for dep in deps.values()):
                status = 'deferred'
            elif state.review or decision['decision'] == 'review' or public['decision'] != 'allow':
                status = 'review'
            else:
                status = 'publish'
        if status == 'conflict' and user is not None:
            s.add(Audit(user=user, action='release_conflict', target=item.release_digest,
                        reason=f'{item.package_id}@{item.version}:{offer.intent.route.source}'))
        entries[item.id] = {
            'id': item.id, 'pin': {'namespace': row.namespace if row else peer.namespace,
                                   'version': item.version, 'sha256': item.sha256},
            'requires': pins, 'status': status, 'sync_in': decision, 'publish': public,
            'approved': (row.reviewed and row.dependencies_approved if row else
                         status == 'publish' and bool(evidence) and approved),
        }
    values = list(entries.values())
    blocked = any(e['status'] in ('denied', 'conflict', 'rejected') for e in values)
    return {'revision': revision(s)[0], 'items': values, 'blocked': blocked,
            'confirm': ir.digest([offer.mac, values])}


@router.post('/preview')
def preview(request: Request, actor: Admin, body: Offer):
    state = request.app.state
    with state.db.session() as s:
        return plan(s, state, body)


@router.post('/confirm')
def confirm(request: Request, actor: Admin, body: Confirmation):
    state = request.app.state
    with state.db.session(write=True) as s:
        result = plan(s, state, body.offer, actor.user)
        if result['confirm'] != body.confirm:
            raise HTTPException(409, STALE)
        if result['blocked']:
            return JSONResponse({'detail': 'sync_blocked'}, 403)
        peer = body.offer.intent.route.peer(state, outbound=False)
        grants = []
        for index, item in enumerate(result['items']):
            if item['status'] in COPY:
                snapshot = ir.digest(item)
                grant = peer.sign('grant', body.offer.mac, body.confirm, index, snapshot)
                grants.append({'index': index, 'snapshot': snapshot, 'grant': grant})
        return {'grants': grants}


def check_ticket(s, state, body):
    ticket = body.ticket
    peer = ticket.offer.intent.route.peer(state, outbound=False)
    body.verify(peer)
    result = plan(s, state, ticket.offer)
    entry = result['items'][ticket.index]
    if result['blocked'] or entry['status'] not in COPY or ir.digest(entry) != ticket.snapshot:
        raise HTTPException(409, STALE)
    return entry


@router.post('/import')
def receive(request: Request, actor: Admin, body: Delivery):
    state = request.app.state
    ticket = body.ticket
    route = ticket.offer.intent.route
    with state.db.session() as s:
        entry = check_ticket(s, state, body)
    item = ticket.offer.items[ticket.index]
    if not body.intact():
        raise HTTPException(422, 'sync_integrity_error')
    raw = body.raw.encode()
    try:
        draft = publishing.Draft(raw=body.raw, namespace=entry['pin']['namespace'], request_id=str(uuid4()),
                                 requires=entry['requires'], **body.metadata)
    except ValidationError:
        raise HTTPException(422, 'sync_invalid_metadata') from None
    # Same sandbox and closed local dependency checks as an ordinary submission, outside the write lock.
    doc = publishing.prepare(state.db, draft)
    if (doc['id'], doc['package_id'], doc['version']) != (item.id, item.package_id, item.version):
        raise HTTPException(422, 'sync_identity_mismatch')
    with state.db.session(write=True) as s:
        check_ticket(s, state, body)
        targets = publishing.available(s, doc)
        if (doc['release_digest'] != item.release_digest
                or publishing.dependency_digests(targets) != item.requires):
            raise HTTPException(422, 'sync_digest_mismatch')
        peer = route.peer(state, outbound=False)
        evidence = reviews.external(doc, s)
        facts = publishing.facts(doc, targets, reviewed=bool(evidence))
        facts.update({'peer.id': route.source, 'peer.trusted': peer.trusted})
        decision = evaluate(s, 'sync_in', facts, actor.user)
        if decision != entry['sync_in'] or decision['decision'] == 'deny':
            return JSONResponse({'detail': STALE}, 409)
        reviews.accept(s, doc)
        if any(not policy.is_visible(s, dep) for dep in targets.values()):
            raise HTTPException(409, STALE)
        if not s.get(Namespace, draft.namespace):
            s.add(Namespace(name=draft.namespace, owner=actor.user))
        blob = s.get(Blob, item.sha256)
        if not blob:
            s.add(Blob(sha256=item.sha256, raw=raw))
        elif blob.raw != raw:
            raise HTTPException(503, 'sync_corrupt_blob')
        row = Submission(user=actor.user, request_id=draft.request_id, fingerprint=ticket.grant,
                         status='pending', receipt={})
        s.add(row)
        s.flush()
        published = None
        if entry['status'] == 'publish' and not state.review and decision['decision'] == 'allow':
            published = publishing.publish(s, doc, targets, actor.user, reviewed=False)
            if not published:
                raise HTTPException(409, STALE)
            row.status = 'published'
        result = {'submission_id': row.id, 'status': row.status, 'url': publishing.link(doc)}
        row.receipt = {**result, 'request_id': draft.request_id, 'release': published or doc, 'sync_from': route.source}
        s.add(Audit(user=actor.user, action='sync_' + row.status, target=item.release_digest, reason=route.source))
        return result
