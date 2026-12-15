import json
import os
import time
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization as pem
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from registry.backend import reviews
from registry.backend.db import Release, Submission
from registry.tests.test_policy import PREVIEW, activate, get
from registry.tests.test_registry import ADMIN, DECIDE, MOD, PKG, SUB, client, draft, post, site, token
from workshop.attest import fingerprint, issue, key_id, subject, verify

STANDARD = {'id': 'community', 'jurisdiction': 'local', 'version': '2'}
FEED = '/v1/reviews'


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in ('KEY', 'PASSWORD_FILE', 'TTL', 'POLICY_ID', 'JURISDICTION', 'POLICY_VERSION'):
        monkeypatch.delenv('REGISTRY_REVIEW_' + name, raising=False)
    monkeypatch.delenv('REGISTRY_TRUSTED_REVIEWS', raising=False)
    monkeypatch.delenv('REGISTRY_TRUSTED_ISSUERS', raising=False)


@pytest.fixture
def signer(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    path, password = tmp_path / 'key.pem', tmp_path / 'password'
    path.write_bytes(key.private_bytes(pem.Encoding.PEM, pem.PrivateFormat.PKCS8, pem.BestAvailableEncryption(b'secret')))
    password.write_bytes(b'secret\n')
    monkeypatch.setenv('REGISTRY_REVIEW_KEY', str(path))
    monkeypatch.setenv('REGISTRY_REVIEW_PASSWORD_FILE', str(password))
    monkeypatch.setenv('REGISTRY_REVIEW_POLICY_ID', STANDARD['id'])
    monkeypatch.setenv('REGISTRY_REVIEW_POLICY_VERSION', STANDARD['version'])
    return key


def decide(c, **body):
    r = c.post(DECIDE, headers=ADMIN, json=body)
    assert r.is_success, r.text
    return r.json()


def coord(doc):
    return {k: doc[k] for k in ('namespace', 'id', 'version')}


def review(key, doc, result='approved', policy=STANDARD, **kwargs):
    return issue(key, 'content_review', {'subject': subject(doc), 'policy': policy, 'result': result}, **kwargs)


def test_original_and_binding(client):
    c = client
    uploader, _ = token(c, 'mirror')
    doc = post(c, draft())['release']
    key = Ed25519PrivateKey.generate()
    original = [issue(key, kind, {'subject': subject(doc)}) for kind in ('authorship', 'release')]
    original.append(review(key, doc))
    body = draft(namespace='mirror', attestations=original)
    for change in [{'license': 'GPL'}, {'raw': body['raw'] + '#'}, {'attestations': [{}]},
                   {'attestations': [dict(original[0], signature=original[1]['signature'])]}]:
        bad = {**body, **change, 'request_id': str(uuid4())}
        assert c.post(SUB, json=bad, headers=uploader).status_code == 422
    receipt = post(c, body, uploader)
    assert receipt['release']['attestations'] == original
    assert c.get(receipt['url'] + '/manifest').content == body['raw'].encode()
    assert post(c, body, uploader) == receipt
    assert c.post(SUB, json=dict(body, attestations=original[:1]), headers=uploader).status_code == 409
    facts = c.post(PREVIEW, json={'release': coord(receipt['release'])}, headers=ADMIN).json()['facts']
    assert not facts['review.accepted'] and not facts['signature.trusted']
    assert c.get(FEED + '/key').json()['key_id'] is None and c.get(FEED).json()['items'] == []


def test_sign_reject_and_retain_original(client, signer, monkeypatch):
    c = client
    doc = post(c, draft())['release']
    author = Ed25519PrivateKey.generate()
    original = [issue(author, 'release', {'subject': subject(doc)})]
    c.app.state.review = True
    uploader, _ = token(c, 'mirror')
    body = draft(namespace='mirror', attestations=original)
    receipt = post(c, body, uploader)
    assert receipt['status'] == 'pending'
    result = decide(c, action='approve', submission_id=receipt['submission_id'])
    assert result['release']['attestations'] == original
    assert result['release']['release_digest'] == doc['release_digest']
    assert post(c, body, uploader) == receipt
    with c.app.state.db.session() as s:
        assert s.get(Submission, receipt['submission_id']).receipt == receipt
        assert s.get(Release, 2).document['attestations'] == original
    info = c.get(FEED + '/key').json()
    assert info['key_id'] == key_id(signer) != key_id(author)
    a = verify(result['site_review'])
    assert a['type'] == 'content_review' and a['subject'] == subject(doc) and a['policy'] == STANDARD
    assert a['result'] == 'approved' and a['key_id'] == info['key_id'] and a['expires_at'] > time.time()
    monkeypatch.setenv('REGISTRY_TRUSTED_ISSUERS', json.dumps({doc['package_id']: {'issuer': key_id(signer), 'history': []}}))
    facts = c.post(PREVIEW, json={'release': coord(result['release'])}, headers=ADMIN).json()['facts']
    assert facts['review.accepted'] and not facts['signature.trusted']
    assert c.get(FEED, params={'release_digest': doc['release_digest']}).json()['items'][0]['envelope'] == result['site_review']
    other = post(c, draft('other'))
    refused = decide(c, action='reject', submission_id=other['submission_id'], reason='private reason')
    assert verify(refused['site_review'])['result'] == 'rejected'
    feed = c.get(FEED + '?after=1')
    assert len(feed.json()['items']) == 1 and 'private reason' not in feed.text
    assert c.get(other['url']).status_code == 404
    c.app.state.private = True
    assert c.get(FEED).status_code == 401


def test_key_configuration_fails_closed(client, signer, monkeypatch, tmp_path):
    c = client
    c.app.state.review = True
    item = post(c, draft())
    body = {'action': 'approve', 'submission_id': item['submission_id']}
    (tmp_path / 'password').write_bytes(b'wrong')
    assert c.post(DECIDE, headers=ADMIN, json=body).status_code == 503
    (tmp_path / 'key.pem').write_bytes(signer.private_bytes(pem.Encoding.PEM, pem.PrivateFormat.PKCS8, pem.NoEncryption()))
    assert c.post(DECIDE, headers=ADMIN, json=body).status_code == 503
    monkeypatch.delenv('REGISTRY_REVIEW_PASSWORD_FILE')
    assert c.post(DECIDE, headers=ADMIN, json=body).status_code == 503
    assert c.get(FEED).json()['items'] == [] and c.get(item['url']).status_code == 404
    monkeypatch.delenv('REGISTRY_REVIEW_KEY')
    assert 'site_review' not in decide(c, **body)


def test_policy_denial_and_rotated_key(client, signer, tmp_path):
    c = client
    c.app.state.review = True
    item = post(c, draft())
    policy = get(c)['policy']
    activate(c, dict(policy, rules=[]))
    approve = {'action': 'approve', 'submission_id': item['submission_id']}
    assert c.post(DECIDE, headers=ADMIN, json=approve).status_code == 403
    assert c.get(FEED).json()['items'] == []
    activate(c, policy, 2)
    signed = decide(c, **approve)['site_review']
    other = Ed25519PrivateKey.generate()
    (tmp_path / 'key.pem').write_bytes(other.private_bytes(pem.Encoding.PEM, pem.PrivateFormat.PKCS8,
                                                          pem.BestAvailableEncryption(b'secret')))
    revoke = {'action': 'revoke', 'target': fingerprint(signed), 'reason': '换钥'}
    assert c.post(DECIDE, headers=ADMIN, json=revoke).status_code == 409
    for key in [other, signer]:
        envelope = issue(key, 'revocation', {'target': fingerprint(signed)})
        decide(c, action='import_revocation', envelope=envelope, reason='离线撤销')
        assert c.get(item['url']).is_success == (key is other)
    assert c.get(FEED).json()['items'][0]['revocation'] == envelope
    assert verify(c.get(FEED).json()['items'][0]['envelope'])['key_id'] == key_id(signer)


@pytest.mark.parametrize('expired', [True, False])
def test_invalidation_and_rereview(client, signer, expired, monkeypatch):
    c = client
    c.app.state.review = True
    item = post(c, draft())
    approved = decide(c, action='approve', submission_id=item['submission_id'])
    doc, signed = approved['release'], approved['site_review']
    c.app.state.review = False
    child = post(c, draft('child', deps=[doc]))
    root = post(c, draft('root', deps=[child['release']]))
    target = fingerprint(signed)
    if expired:
        monkeypatch.setattr(reviews.time, 'time', lambda: signed['statement']['expires_at'])
    else:
        nonadmin, _ = token(c, 'somebody')
        revoke = {'action': 'revoke', 'target': target, 'reason': '失效'}
        assert c.post(DECIDE, headers=nonadmin, json=revoke).status_code == 403
        revocation = decide(c, **revoke)['revocation']
        assert verify(revocation)['target'] == target and verify(revocation)['key_id'] == key_id(signer)
        assert c.post(DECIDE, headers=ADMIN, json=revoke).status_code == 409
        assert c.get(FEED).json()['items'][0]['revocation'] == revocation
    for url in [PKG, '/v1/community/packages']:
        assert not c.get(url).json()['items']
    for r in [item, child, root]:
        assert c.get(r['url']).status_code == c.get(r['url'] + '/manifest').status_code == 404
    assert c.post(SUB, headers=ADMIN, json=draft('new', deps=[doc])).status_code == 422
    trial = c.post(PREVIEW, headers=ADMIN, json={'release': coord(doc)}).json()
    assert not trial['facts']['review.accepted'] and not trial['after'] and not trial['before']
    activate(c, get(c)['policy'])
    assert not c.get(PKG).json()['items']
    entry, = c.get(MOD + '/queue', headers=ADMIN).json()['rereviews']
    assert entry['fingerprint'] == target
    detail = c.get(MOD + '/rereviews/' + str(entry['release_id']), headers=ADMIN).json()
    assert detail['raw'] == draft()['raw']
    retry = {'action': 'rereview', **coord(doc), 'target': target, 'reason': '重新审阅'}
    renewed = decide(c, **retry)
    assert renewed['fingerprint'] != target and c.get(root['url'] + '/manifest').is_success
    assert c.post(DECIDE, headers=ADMIN, json=retry).status_code == 409
    decide(c, action='withdraw', **coord(doc), reason='永久下架')
    assert c.post(DECIDE, headers=ADMIN, json=dict(retry, target=renewed['fingerprint'])).status_code == 409
    assert c.get(root['url'] + '/manifest').status_code == 410


def test_explicit_trust_revocation_and_no_inheritance(client, monkeypatch):
    c = client
    doc = post(c, draft())['release']
    key, fake = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    now = int(time.time())
    good = review(key, doc)
    trusted = [{'key_id': key_id(key), 'policy': STANDARD, 'max_age': 600}]
    monkeypatch.setenv('REGISTRY_TRUSTED_REVIEWS', json.dumps(trusted))
    policy = get(c)['policy']
    policy['rules'][1]['when'] = {'get': 'review.accepted'}
    activate(c, policy)
    revoke = issue(key, 'revocation', {'target': fingerprint(good)})
    forged = issue(fake, 'revocation', {'target': fingerprint(good)})
    for i, bad in enumerate([review(fake, doc, issuer=key_id(key)), review(key, doc, 'rejected'),
                             review(key, doc, policy=dict(STANDARD, version='old')),
                             review(key, doc, policy=dict(STANDARD, jurisdiction='other')),
                             review(key, doc, issued_at=now-601),
                             review(key, doc, issued_at=now-60, expires_at=now-1)]):
        assert post(c, draft(namespace=f'wrong{i}', attestations=[bad]))['status'] == 'pending'
    item = post(c, draft(namespace='trusted', attestations=[good, forged]))
    assert item['status'] == 'published'
    trial = c.post(PREVIEW, headers=ADMIN, json={'release': coord(item['release'])}).json()
    assert trial['facts']['review.accepted'] and not trial['facts']['signature.trusted']
    assert post(c, draft(namespace='copy'))['status'] == 'pending'
    monkeypatch.delenv('REGISTRY_TRUSTED_REVIEWS')
    assert c.get(item['url']).status_code == 404
    monkeypatch.setenv('REGISTRY_TRUSTED_REVIEWS', json.dumps(trusted))
    assert c.get(item['url']).is_success
    assert post(c, draft(namespace='revoked', attestations=[good, revoke]))['status'] == 'pending'
    assert c.get(item['url']).status_code == 404
    assert post(c, draft(namespace='replayed', attestations=[good]))['status'] == 'pending'


@pytest.mark.skipif(os.getenv('REGISTRY_TEST_BROWSER') != '1', reason='opt-in Chromium test')
def test_browser_review(client, signer):
    from playwright.sync_api import sync_playwright

    client.app.state.review = True
    item = post(client, draft())
    decide(client, action='approve', submission_id=item['submission_id'])

    def handle(route):
        req = route.request
        assert req.url.startswith('https://testserver/')
        response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM'))
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.route('**/*', handle)
        page.goto('https://testserver/')
        page.locator('#account button').click()
        page.get_by_placeholder('访问令牌').fill('test-root')
        submit = page.locator('dialog button[type=submit]')
        submit.click()
        page.get_by_text('本站审核记录', exact=True).click()
        page.get_by_text('签名有效', exact=True).wait_for()
        for width in (1280, 390):
            page.set_viewport_size({'width': width, 'height': 800})
            assert page.locator('dialog').evaluate('d => d.scrollWidth <= d.clientWidth')
        page.get_by_text('撤销此声明').click()
        page.locator('dialog textarea').fill('需要复审')
        submit.click()
        page.get_by_text('复审', exact=True).click()
        assert client.get(item['url']).status_code == 404
        page.get_by_text('复审通过并重新签署').click()
        page.locator('dialog textarea').fill('重新签署')
        submit.click()
        page.locator('dialog').wait_for(state='hidden')
        assert client.get(item['url']).is_success
        browser.close()
