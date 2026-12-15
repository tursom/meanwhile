import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from registry.backend.db import Policy
from registry.tests.test_registry import ADMIN, DECIDE, MOD, PKG, SUB, client, draft, post, site, token

URL = '/v1/admin/policy'
PREVIEW = URL + '/preview'


def get(c):
    return c.get(URL, headers=ADMIN).json()


def activate(c, policy, revision=1):
    reply = c.put(URL, headers=ADMIN, json={'policy': policy, 'expected_revision': revision})
    assert reply.is_success, reply.text
    return reply.json()


def rule(action='publish', when=True, decision='allow', name='rule'):
    return {'id': name, 'actions': [action], 'decision': decision, 'reason': name, 'when': when}


def test_explicit_signed_authority_and_live_revocation(client, monkeypatch):
    from workshop import attest
    from registry.backend import policy
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    issuer_key = Ed25519PrivateKey.generate()
    issuer = attest.key_id(issuer_key)
    published = post(client, draft('signed'))['release']
    other = draft('signed', namespace='other')
    proof = attest.issue(issuer_key, 'release', {'subject': attest.subject(published)})
    signed = dict(published, attestations=[proof])
    assert not policy.trusted(signed)
    pin = {published['package_id']: {'issuer': issuer, 'history': []}}
    monkeypatch.setenv('REGISTRY_TRUSTED_ISSUERS', json.dumps(pin))
    assert policy.trusted(signed)
    assert not policy.trusted(dict(published, attestations=[attest.issue(issuer_key, 'authorship',
                              {'subject': attest.subject(published)})]))
    other.update(attestations=[proof])
    row = post(client, other)['release']
    doc = get(client)['policy']
    doc['rules'] = [rule(when={'get': 'signature.trusted'})]
    activate(client, doc)
    path = '/v1/packages/other/signed/versions/' + row['version']
    assert client.get(path + '/manifest').status_code == 200
    pin[published['package_id']]['history'] = attest.transition([], [issuer_key], 'revocation',
                                                               {'target': attest.fingerprint(proof)})
    monkeypatch.setenv('REGISTRY_TRUSTED_ISSUERS', json.dumps(pin))
    assert client.get(path + '/manifest').status_code != 200


def test_example_and_offline_preview(client):
    c = client
    example = (Path(__file__).parents[1] / 'POLICY_IR.md').read_text().split('```json\n')[1].split('```')[0]
    doc = json.loads(example)
    before = get(c)

    def preview(action, facts):
        reply = c.post(PREVIEW, headers=ADMIN, json={'policy': doc, 'action': action, 'facts': facts})
        assert reply.is_success, reply.text
        return reply.json()

    upload = {'actor.authenticated': True, 'release.bytes': 8 << 20}
    assert preview('upload', upload)['decision'] == 'review'
    upload['release.bytes'] += 1
    result = preview('upload', upload)
    assert result['decision'] == 'deny' and result['reason'] == 'over_site_limit'
    assert len(result['matches']) == 2 and result['facts'] == upload
    doc['rules'].reverse()
    assert preview('upload', upload)['matches'] == result['matches']
    peer = {'peer.trusted': True, 'review.accepted': True, 'release.bytes': 100,
            'package.id': '0194a72e-7c80-7b25-8c6e-5f1a3d927846'}
    assert preview('sync_in', peer)['decision'] == 'allow'
    assert preview('sync_in', {**peer, 'peer.trusted': False})['decision'] == 'deny'
    assert preview('sync_out', {**peer, 'site.listed': True})['decision'] == 'allow'
    assert preview('publish', {})['reason'] == 'evaluation_failed'
    doc['rules'] = [rule(when={'op': 'not', 'args': [{'get': 'signature.trusted'}]})]
    assert preview('publish', {})['decision'] == 'deny'
    assert get(c) == before and not c.get(MOD + '/audit', headers=ADMIN).json()['items']


def test_admin_and_static_validation(client):
    c = client
    owner, _ = token(c, scope='owner')
    before = get(c)
    for method, path in [('get', URL), ('put', URL), ('post', PREVIEW)]:
        for headers, status in [({}, 401), (owner, 403)]:
            reply = c.request(method, path, headers=headers, **({} if method == 'get' else {'json': {}}))
            assert reply.status_code == status
    nested = True
    for _ in range(16):
        nested = {'op': 'not', 'args': [nested]}
    wrong = [rule(when=0), rule(when=nested), rule(when={'get': 'actor.authenticated'}),
             rule('upload', {'get': 'peer.id'}), rule('sync_out', decision='review'), rule('other'),
             rule(when={'get': 'host.token'}), rule(when={'op': 'eq', 'args': [1, True]}),
             rule(when={'op': 'gt', 'args': ['1', '0']}), rule(when={'op': 'or', 'args': []}),
             rule(when={'op': 'eq', 'args': [2**53, 2**53]}), rule(when={'op': 'call', 'args': [True]}),
             dict(rule(), actions=['publish', 'upload'], when={'get': 'actor.authenticated'}),
             dict(rule(), script='no')]
    invalid = [{'default': 'allow'}, {'ir': 'story.rules/2'}, {'rules': [rule(), rule()]},
               {'rules': [rule(name=str(i)) for i in range(65)]}, *({'rules': [r]} for r in wrong)]
    for change in invalid:
        payload = {'policy': {**before['policy'], **change}}
        assert c.post(PREVIEW, headers=ADMIN, json=payload).status_code == 422
        assert c.put(URL, headers=ADMIN, json=dict(payload, expected_revision=1)).status_code == 422
    for body in [b'{"policy":{},"policy":{}}', b'{"action":"upload","facts":{"release.bytes":1,"release.bytes":2}}',
                 b'{"action":"publish","facts":{"review.accepted":1}}', b'[' * 2000]:
        reply = c.post(PREVIEW, headers={**ADMIN, 'Content-Type': 'application/json'}, content=body)
        assert reply.status_code == 422
    assert get(c) == before


def test_review_and_host_checks(client):
    c = client
    owner, _ = token(c, scope='owner')
    doc = get(c)['policy']
    doc['rules'] = [rule('upload', decision='review', name='submit'), rule(when={'get': 'review.accepted'})]
    activate(c, doc)
    assert c.post(SUB, headers=owner, json=draft(namespace='other')).status_code == 403
    assert c.post(SUB, headers=owner, json=draft(facts={'review.accepted': True})).status_code == 422
    first = post(c, draft(), owner)
    assert first['status'] == 'pending' and c.get(first['url']).status_code == 404
    verdict = {'action': 'approve', 'submission_id': first['submission_id']}
    assert c.post(DECIDE, headers=owner, json=verdict).status_code == 403
    activate(c, dict(doc, rules=[]), 2)
    assert c.post(DECIDE, headers=ADMIN, json=verdict).status_code == 403
    assert c.get(first['url']).status_code == 404
    assert c.post(SUB, headers=ADMIN, json=draft('other')).status_code == 403
    doc['rules'][0]['decision'] = 'allow'
    activate(c, doc, 3)
    assert c.post(DECIDE, headers=ADMIN, json=verdict).json()['status'] == 'published'
    assert post(c, draft('other'))['status'] == 'pending'  # auto-listing isn't review evidence
    c.app.state.review = True
    doc['rules'][1]['when'] = True
    activate(c, doc, 4)
    assert post(c, draft('third'))['status'] == 'pending'
    logs = c.get(MOD + '/audit', headers=ADMIN).json()['items']
    assert any(r['action'] == 'policy_publish' and json.loads(r['reason'])['decision'] == 'deny' for r in logs)


def test_current_visibility_and_closure(client):
    c = client
    owner, _ = token(c, 'bob', 'owner')
    c.post('/v1/community/authors/bob/follow', headers=ADMIN, json={'enabled': True}).raise_for_status()
    base = post(c, draft(namespace='bob'), owner)
    child = post(c, draft('kit', deps=[base['release']]))
    original = get(c)['policy']
    condition = {'op': 'eq', 'args': [{'get': 'package.id'}, base['release']['package_id']]}
    doc = dict(original, rules=original['rules'] + [rule('publish', condition, 'deny', 'block')])
    coord = {'namespace': 'alice', 'id': 'kit', 'version': '1.0.0'}
    preview = c.post(PREVIEW, headers=ADMIN, json={'policy': doc, 'release': coord}).json()
    assert preview['before'] and not preview['after'] and preview['reason'] == 'dependency_unavailable'
    assert preview['facts']['release.digest'] == child['release']['release_digest']
    assert c.post(PREVIEW, headers=ADMIN, json={'release': coord, 'facts': {}}).status_code == 422
    assert preview['impact']['lost'] == 2 and len(c.get(PKG).json()['items']) == 2
    assert activate(c, doc)['impact'] == preview['impact']
    for receipt in (base, child):
        assert c.get(receipt['url']).status_code == c.get(receipt['url'] + '/manifest').status_code == 404
    for path in [PKG, PKG + '?namespace=bob&id=demo&sort=version', '/v1/community/packages', '/v1/community/feed']:
        assert c.get(path, headers=ADMIN).json()['items'] == []
    assert c.get('/v1/community/me', headers=ADMIN).json()['unread'] == 0
    assert c.get('/v1/community/releases/bob/demo/1.0.0/posts').status_code == 410
    assert c.post(SUB, headers=ADMIN, json=draft('new', deps=[child['release']])).status_code == 422
    assert activate(c, original, 2)['impact']['gained'] == 2
    assert c.get(child['url'] + '/manifest').is_success
    c.post(DECIDE, headers=ADMIN, json={'action': 'withdraw', 'namespace': 'bob', 'id': 'demo',
                                       'version': '1.0.0', 'reason': '撤回'}).raise_for_status()
    activate(c, original, 3)
    assert not c.get(PKG).json()['items'] and c.get(child['url'] + '/manifest').status_code == 410


def test_host_size_and_dependency_review_evidence(client):
    c = client
    body = draft('base')
    limit = len(body['raw'].encode())
    doc = get(c)['policy']
    size = {'op': 'gt', 'args': [{'get': 'release.bytes'}, limit]}
    activate(c, dict(doc, rules=doc['rules'] + [rule('upload', size, 'deny', 'too_large')]))
    bad = draft(raw=body['raw'] + '#')
    assert len(bad['raw']) < limit
    reply = c.post(SUB, headers=ADMIN, json=bad)
    assert reply.status_code == 403 and reply.json()['detail'] == 'upload_denied'
    direct = post(c, body)['release']
    doc['rules'][1]['when'] = {'get': 'dependencies.approved'}
    activate(c, doc, 2)
    pending = post(c, draft('child', deps=[direct]))
    assert pending['status'] == 'pending'
    verdict = {'action': 'approve', 'submission_id': pending['submission_id']}
    assert c.post(DECIDE, headers=ADMIN, json=verdict).status_code == 403
    c.app.state.review = True
    root = post(c, draft('reviewed'))
    verdict['submission_id'] = root['submission_id']
    reviewed = c.post(DECIDE, headers=ADMIN, json=verdict).json()['release']
    c.app.state.review = False
    assert post(c, draft('ok', deps=[reviewed]))['status'] == 'published'


def test_concurrency_persistence_and_failure(site):
    with TestClient(site) as c:
        receipt = post(c, draft())
        doc = get(c)['policy']

        def update(_):
            return c.put(URL, headers=ADMIN, json={'expected_revision': 1, 'policy': doc}).status_code

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(update, range(2))) == [200, 409]
    with TestClient(site) as c:
        assert get(c)['revision'] == 2
        with site.state.db.session(write=True) as s:
            s.get(Policy, 2).digest = 'bad'
        for path in [PKG, receipt['url'], receipt['url'] + '/manifest', '/v1/community/packages']:
            assert c.get(path).status_code == 503
        assert c.post(SUB, headers=ADMIN, json=draft('other')).status_code == 503
