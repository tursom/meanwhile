import json
import time
from copy import copy, deepcopy

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from starlette.datastructures import State

from registry.backend.main import app
from registry.backend.sync_protocol import Peer
from registry.tests.test_policy import activate, get, rule
from registry.tests.test_registry import (
    ADMIN,
    DECIDE,
    MOD,
    PKG,
    SUB,
    draft,
    post,
    token,
)
from workshop.attest import issue, key_id, subject

URL = '/v1/admin/sync/'
KEY = '1a' * 32


def configure(c, *rules, upload=True):
    settings = get(c)
    doc = settings['policy']
    doc['rules'] = [rule(name='public'), *rules]
    if upload:
        doc['rules'].append(rule('upload', name='manual'))
    activate(c, doc, settings['revision'])


def site():
    local = copy(app)
    local.state = State()
    local.middleware_stack = None
    return local


@pytest.fixture
def pair(tmp_path, monkeypatch):
    for key in ('SYNC_PEERS', 'TRUSTED_REVIEWS', 'TRUSTED_ISSUERS', 'REVIEW_KEY', 'REVIEW_PASSWORD_FILE'):
        monkeypatch.delenv('REGISTRY_' + key, raising=False)
    monkeypatch.setenv('REGISTRY_ADMIN_TOKEN', 'test-root')
    monkeypatch.setenv('REGISTRY_PRIVATE', '0')
    monkeypatch.setenv('REGISTRY_REQUIRE_REVIEW', '0')
    monkeypatch.setenv('REGISTRY_DATABASE_URL', f'sqlite:///{tmp_path}/source.sqlite')
    with TestClient(site()) as a:
        monkeypatch.setenv('REGISTRY_DATABASE_URL', f'sqlite:///{tmp_path}/target.sqlite')
        with TestClient(site()) as b:
            a.app.state.sync_peers[b.app.state.db.site_id] = Peer(key=KEY, trusted=True, outbound=True)
            b.app.state.sync_peers[a.app.state.db.site_id] = Peer(key=KEY, trusted=True, namespace='mirror_a')
            configure(a, rule('sync_out', {'get': 'peer.trusted'}))
            configure(b, rule('sync_in', {'get': 'peer.trusted'}), upload=False)
            yield a, b


def call(c, action, body, status=200):
    r = c.post(URL + action, headers=ADMIN, json=body)
    assert r.status_code == status, r.text
    return r.json()


def intent(a, b, name='demo'):
    route = {'source': a.app.state.db.site_id, 'target': b.app.state.db.site_id, 'namespace': 'alice',
             'id': name, 'version': '1.0.0', 'expires': int(time.time()) + 300}
    return call(b, 'intent', route)


def preview(a, b, name='demo'):
    offer = call(a, 'offer', intent(a, b, name))['offer']
    plan = call(b, 'preview', offer)
    return {'offer': offer, 'confirm': plan['confirm']}, plan


def tickets(b, confirmation):
    return [{**confirmation, **g} for g in call(b, 'confirm', confirmation)['grants']]


def deliver(a, b, ticket):
    return call(b, 'import', {'ticket': ticket, **call(a, 'export', ticket)})


def audit(c):
    return c.get(MOD + '/audit', headers=ADMIN).json()['items']


def test_pair_authentication_and_default_deny(pair):
    a, b = pair
    post(a, draft())
    msg = intent(a, b)
    owner, _ = token(b, scope='owner')
    for action, data in [('intent', msg['route']), ('offer', msg)]:
        assert b.post(URL + action, json=data).status_code == 401
        assert b.post(URL + action, headers=owner, json=data).status_code == 403
    call(b, 'intent', dict(msg['route'], trusted=True), 422)
    call(b, 'intent', dict(msg['route'], expires=1), 409)
    call(a, 'offer', dict(msg, mac='0' * 64), 403)
    a.app.state.private = True
    call(a, 'offer', msg, 403)
    a.app.state.private = False
    configure(a)
    out = call(a, 'offer', msg)
    assert not out['offer'] and out['sync_out'][0]['decision'] == 'deny'
    b.app.state.sync_peers.clear()
    call(b, 'intent', msg['route'], 403)


def test_dependencies_only_metadata_until_confirmation(pair):
    a, b = pair
    base = post(a, draft('base'))['release']
    body = draft(deps=[base], description='public-description')
    root = post(a, body)['release']
    before = audit(a), audit(b)
    request, plan = preview(a, b)
    assert [i['id'] for i in plan['items']] == ['base', 'demo']
    assert all(i['status'] == 'publish' for i in plan['items'])
    assert not b.get(PKG).json()['items'] and before == (audit(a), audit(b))
    assert not any(x in json.dumps(request) for x in ('raw', 'public-description', 'test-root', 'submission_id'))
    call(b, 'confirm', dict(request, confirm='0' * 64), 409)
    grants = tickets(b, request)
    child = {'ticket': grants[1], **call(a, 'export', grants[1])}
    call(b, 'import', child, 422)
    first = deliver(a, b, grants[0])
    assert first['status'] == 'published'
    second = deliver(a, b, grants[1])
    assert b.get(second['url'] + '/manifest').content == body['raw'].encode()
    result = b.get(second['url']).json()
    assert result['release_digest'] == root['release_digest']
    assert result['requires']['base']['namespace'] == 'mirror_a'
    call(b, 'import', child, 409)
    assert not tickets(b, preview(a, b)[0])
    assert b.post(SUB, headers=ADMIN, json=draft('other')).status_code == 403
    logs = [json.loads(r['reason']) for r in audit(b) if r['action'] == 'policy_sync_in']
    assert logs and all(d['peer'] == a.app.state.db.site_id for d in logs)


def test_review_then_continue(pair):
    a, b = pair
    base = post(a, draft('base'))['release']
    post(a, draft(deps=[base]))
    configure(b, rule('sync_in', decision='review'))
    request, plan = preview(a, b)
    assert [i['status'] for i in plan['items']] == ['review', 'deferred']
    grant, = tickets(b, request)
    saved = deliver(a, b, grant)
    assert saved['status'] == 'pending' and b.get(saved['url']).status_code == 404
    assert not tickets(b, preview(a, b)[0])
    queue = b.get(MOD + '/queue', headers=ADMIN).json()['submissions']
    assert queue[0]['sync_from'] == a.app.state.db.site_id
    verdict = {'action': 'approve', 'submission_id': saved['submission_id']}
    assert b.post(DECIDE, headers=ADMIN, json=verdict).json()['status'] == 'published'
    grant, = tickets(b, preview(a, b)[0])
    saved = deliver(a, b, grant)
    assert saved['status'] == 'pending'
    verdict = {'action': 'reject', 'reason': 'refused', 'submission_id': saved['submission_id']}
    assert b.post(DECIDE, headers=ADMIN, json=verdict).is_success
    assert preview(a, b)[1]['blocked']


def test_inbound_denial_conflict_and_source_dependency_denial(pair):
    a, b = pair
    base = post(a, draft('base'))['release']
    post(a, draft(deps=[base]))
    match = {'op': 'eq', 'args': [{'get': 'release.digest'}, base['release_digest']]}
    configure(b, rule('sync_in'), rule('sync_in', match, 'deny', 'stop'))
    request, plan = preview(a, b)
    assert plan['blocked'] and plan['items'][0]['sync_in']['reason'] == 'stop'
    call(b, 'confirm', request, 403)
    assert not b.get(PKG).json()['items']
    configure(b, rule('sync_in'))
    post(b, draft('base', license='other'))
    request, plan = preview(a, b)
    assert plan['blocked'] and plan['items'][0]['status'] == 'conflict'
    call(b, 'confirm', request, 403)
    assert any(r['action'] == 'release_conflict' for r in audit(b))
    configure(a, rule('sync_out'), rule('sync_out', match, 'deny', 'stop'))
    assert call(a, 'offer', intent(a, b))['offer'] is None


def test_tamper_and_stale_plans(pair):
    a, b = pair
    post(a, draft())
    request, _ = preview(a, b)
    forged = deepcopy(request['offer'])
    forged['items'][0]['size'] += 1
    call(b, 'preview', forged, 403)
    grant, = tickets(b, request)
    call(a, 'export', dict(grant, grant='0' * 64), 403)
    delivery = {'ticket': grant, **call(a, 'export', grant)}
    call(b, 'import', dict(delivery, proof='0' * 64), 403)
    call(b, 'import', dict(delivery, raw=delivery['raw'] + '#'), 422)
    call(b, 'import', dict(delivery, metadata=dict(delivery['metadata'], license='other')), 422)
    configure(b, rule('sync_in'))
    call(b, 'confirm', request, 409)
    call(b, 'import', delivery, 409)
    configure(a, rule('sync_out'))
    call(a, 'export', grant, 409)
    grant, = tickets(b, preview(a, b)[0])
    a.post(DECIDE, headers=ADMIN, json={'action': 'withdraw', 'namespace': 'alice', 'id': 'demo',
                                       'version': '1.0.0', 'reason': 'removed'}).raise_for_status()
    call(a, 'export', grant, 404)
    assert not b.get(PKG).json()['items']


def test_original_attestations_rechecked_locally(pair, monkeypatch):
    a, b = pair
    doc = post(a, draft(namespace='original'))['release']
    key = Ed25519PrivateKey.generate()
    standard = {'id': 'sample', 'jurisdiction': 'local', 'version': '1'}
    statement = issue(key, 'content_review', {'policy': standard, 'subject': subject(doc), 'result': 'approved'})
    post(a, draft(attestations=[statement]))
    configure(b, rule('sync_in', {'get': 'review.accepted'}))
    assert preview(a, b)[1]['blocked']
    trust = [{'key_id': key_id(key), 'policy': standard, 'max_age': 600}]
    monkeypatch.setenv('REGISTRY_TRUSTED_REVIEWS', json.dumps(trust))
    request, plan = preview(a, b)
    assert plan['items'][0]['sync_in']['facts']['review.accepted']
    trust[0]['max_age'] += 1
    monkeypatch.setenv('REGISTRY_TRUSTED_REVIEWS', json.dumps(trust))
    call(b, 'confirm', request, 409)
    request, plan = preview(a, b)
    grant, = tickets(b, request)
    saved = deliver(a, b, grant)
    assert b.get(saved['url']).json()['attestations'] == [statement]
    monkeypatch.delenv('REGISTRY_TRUSTED_REVIEWS')
    assert b.get(saved['url'] + '/manifest').status_code != 200


def test_hidden_dependency_invalidates_export(pair):
    a, b = pair
    base = post(a, draft('base'))['release']
    post(a, draft(deps=[base]))
    grants = tickets(b, preview(a, b)[0])
    match = {'op': 'eq', 'args': [{'get': 'release.digest'}, base['release_digest']]}
    configure(a, rule('sync_out'), rule('publish', match, 'deny', 'hidden'))
    for grant in grants:
        call(a, 'export', grant, 404)
    assert not b.get(PKG).json()['items']


def test_issuer_trust_change_before_import(pair, monkeypatch):
    a, b = pair
    doc = post(a, draft(namespace='original'))['release']
    key = Ed25519PrivateKey.generate()
    signed = issue(key, 'release', {'subject': subject(doc)})
    post(a, draft(attestations=[signed]))
    configure(b, rule('sync_in', {'get': 'signature.trusted'}))
    assert preview(a, b)[1]['blocked']
    pins = {doc['package_id']: {'issuer': key_id(key), 'history': []}}
    monkeypatch.setenv('REGISTRY_TRUSTED_ISSUERS', json.dumps(pins))
    grant, = tickets(b, preview(a, b)[0])
    delivery = {'ticket': grant, **call(a, 'export', grant)}
    monkeypatch.delenv('REGISTRY_TRUSTED_ISSUERS')
    call(b, 'import', delivery, 409)
    assert not b.get(PKG).json()['items']
