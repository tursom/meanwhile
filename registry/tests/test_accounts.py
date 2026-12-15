"""Account contract tests. No deployment database, credentials or live IdP."""

import os
import time
from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey
from sqlalchemy import select

from registry.backend import accounts
from registry.backend.db import Audit, Namespace, Token, User
from registry.backend.main import app

ROOT = '/v1/accounts'
ORIGIN = 'https://workshop.test'
ISSUER = 'https://issuer.test/tenant'
ADMIN = {'Authorization': 'Bearer fake-admin'}
LOCAL = {'namespace': 'alice', 'password': 'example-test-only 雪 '}
PROVIDER = {'ISSUER': ISSUER, 'CLIENT_ID': 'workshop', 'CLIENT_SECRET': 'test-secret',
            'REDIRECT_URI': ORIGIN + '/'}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('REGISTRY_DATABASE_URL', f'sqlite:///{tmp_path}/accounts.sqlite')
    monkeypatch.setenv('REGISTRY_ADMIN_TOKEN', 'fake-admin')
    monkeypatch.setenv('REGISTRY_PRIVATE', '1')
    monkeypatch.setenv('REGISTRY_REQUIRE_REVIEW', '0')
    monkeypatch.delenv('REGISTRY_OPEN_SIGNUP', raising=False)
    for key in PROVIDER:
        monkeypatch.delenv('REGISTRY_OIDC_' + key, raising=False)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('REGISTRY_OPEN_SIGNUP', '1')
    with TestClient(app, base_url=ORIGIN, headers={'Origin': ORIGIN}) as c:
        yield c


def bearer(response):
    assert response.status_code == 200, response.text
    assert 'no-store' in response.headers['cache-control']
    assert set(response.json()) == {'id', 'token', 'expires'}
    return {'Authorization': 'Bearer ' + response.json()['token']}


def test_defaults_and_incomplete_config(monkeypatch):
    with TestClient(app) as c:
        assert c.get(ROOT + '/options').json() == {'open_signup': False, 'oidc': False}
        assert c.post(ROOT + '/register', json=LOCAL).status_code == 403
        assert c.post(ROOT + '/oidc/start', json={}).status_code == 404
        assert c.post(ROOT + '/logout', json={}).status_code == 401
    monkeypatch.setenv('REGISTRY_OIDC_CLIENT_SECRET', 'test-secret')
    with pytest.raises(ValueError, match='Incomplete'):
        accounts.configure(app)
    for key, value in PROVIDER.items():
        monkeypatch.setenv('REGISTRY_OIDC_' + key, value)
    monkeypatch.setenv('REGISTRY_OIDC_ISSUER', 'http://issuer.test')
    with pytest.raises(ValueError, match='HTTPS'):
        accounts.configure(app)


def test_password_session_and_issued_tokens(client, monkeypatch):
    c = client
    created = c.post(ROOT + '/register', json=LOCAL)
    first = bearer(created)
    me = c.get('/v1/me', headers=first).json()
    assert me['scope'] == 'owner' and me['namespace'] == 'alice'
    assert me['token_id'] == created.json()['id']
    assert 0 < created.json()['expires'] - time.time() <= 8 * 3600
    assert c.post(ROOT + '/register', json=LOCAL).status_code == 409
    monkeypatch.setenv('REGISTRY_OPEN_SIGNUP', '0')
    accounts.configure(app)
    second = bearer(c.post(ROOT + '/login', json=LOCAL))
    assert first != second and c.get('/v1/me', headers=second).json()['user'] == me['user']
    assert c.post('/v1/tokens', headers=first, json={'namespace': 'alice', 'scope': 'owner'}).status_code == 403
    assert c.post('/v1/tokens', headers=first, json={'namespace': 'bob', 'scope': 'read'}).status_code == 403
    for scope in ('read', 'publish', 'owner'):
        issued = bearer(c.post('/v1/tokens', headers=ADMIN if scope == 'owner' else first,
                               json={'namespace': 'alice', 'scope': scope}))
        assert c.post(ROOT + '/logout', headers=issued, json={}).json() == {'revoked': False}
        assert c.get('/v1/me', headers=issued).json()['scope'] == scope
    assert c.post(ROOT + '/logout', headers=ADMIN, json={}).json() == {'revoked': False}
    assert c.post(ROOT + '/logout', headers=first, json={}).json() == {'revoked': True}
    assert c.get('/v1/me', headers=first).status_code == 401
    assert c.get('/v1/me', headers=second).status_code == 200
    assert c.get('/v1/me', headers=issued).status_code == 200
    with app.state.db.session() as s:
        encoded = s.get(accounts.Password, me['user']).encoded
        assert encoded.startswith('$argon2id$') and LOCAL['password'] not in encoded
        assert s.get(Token, me['token_id']).digest == sha256(created.json()['token'].encode()).hexdigest()
        audit = str(s.execute(select(Audit.target, Audit.reason)).all())
        assert created.json()['token'] not in audit and LOCAL['password'] not in audit


def test_namespace_ownership_and_validation(client):
    c = client
    for invalid in ('short', ' ' * 20, 'a' * 257, 'oops\x00' + LOCAL['password']):
        result = c.post(ROOT + '/register', json={**LOCAL, 'password': invalid})
        assert result.status_code == 422 and invalid not in result.text
    for name in ('admin', 'registry', 'core', 'official'):
        assert c.post(ROOT + '/register', json={**LOCAL, 'namespace': name}).status_code == 403
    assert c.post(ROOT + '/register', json={**LOCAL, 'scope': 'admin'}).status_code == 422
    invite = bearer(c.post('/v1/tokens', headers=ADMIN, json={'namespace': 'alice', 'scope': 'owner'}))
    assert c.post(ROOT + '/register', json=LOCAL).status_code == 409
    denied = c.post(ROOT + '/login', json=LOCAL)
    assert denied.status_code == 401 and LOCAL['password'] not in denied.text
    other = {**LOCAL, 'namespace': 'other'}
    assert c.post(ROOT + '/login', json=other).json() == denied.json()
    assert c.post(ROOT + '/register', json=other).status_code == 200
    wrong = c.post(ROOT + '/login', json={**other, 'password': LOCAL['password'].strip()})
    assert wrong.status_code == 401 and wrong.json() == denied.json()
    assert c.get('/v1/me', headers=invite).json()['namespace'] == 'alice'


def test_concurrent_signup(client):
    with ThreadPoolExecutor(2) as pool:
        results = pool.map(lambda _: client.post(ROOT + '/register', json=LOCAL).status_code, range(2))
        assert sorted(results) == [200, 409]


@pytest.fixture(scope='module')
def key():
    return RSAKey.generate_key(auto_kid=True)


class IdP:
    """Real Authlib + JOSE, intercepted only at the HTTP transport boundary."""

    def __init__(self, key):
        self.key = key
        self.signer = key
        self.meta = {'issuer': ISSUER, 'authorization_endpoint': ISSUER + '/authorize',
                     'token_endpoint': ISSUER + '/token', 'jwks_uri': ISSUER + '/keys',
                     'code_challenge_methods_supported': ['S256'],
                     'id_token_signing_alg_values_supported': ['RS256']}
        self.overrides = {}
        self.exchanges = 0

    def __call__(self, request):
        url = str(request.url)
        if request.method == 'GET':
            assert 'authorization' not in request.headers
            if url == ISSUER + '/.well-known/openid-configuration':
                return httpx2.Response(200, json=self.meta)
            assert url == ISSUER + '/keys'
            return httpx2.Response(200, json={'keys': [self.key.as_dict(private=False)]})
        assert url == ISSUER + '/token' and request.method == 'POST'
        self.exchanges += 1
        assert request.headers['authorization'].startswith('Basic ')
        data = dict(parse_qsl(request.content.decode()))
        assert data['code'] == 'single-use-code' and data['grant_type'] == 'authorization_code'
        assert data['redirect_uri'] == ORIGIN + '/'
        digest = sha256(data['code_verifier'].encode()).digest()
        assert self.query['code_challenge'] == urlsafe_b64encode(digest).decode().rstrip('=')
        now = int(time.time())
        claims = {'sub': 'person-1', 'iss': ISSUER, 'aud': 'workshop', 'iat': now, 'exp': now + 60,
                  'nonce': self.query['nonce'], 'preferred_username': 'alice', **self.overrides}
        signed = jwt.encode({'alg': 'RS256', 'kid': self.key.kid}, claims, self.signer)
        return httpx2.Response(200, json={'access_token': 'provider-only', 'token_type': 'Bearer',
                                         'id_token': signed, 'refresh_token': 'never-persist'})

    def start(self, client, **body):
        response = client.post(ROOT + '/oidc/start', json=body)
        assert response.status_code == 200, response.text
        cookie = response.headers['set-cookie']
        assert all(value in cookie for value in ('Secure', 'HttpOnly', 'SameSite=lax', 'Max-Age=300'))
        assert 'test-secret' not in response.text and 'code_verifier' not in response.text
        self.query = dict(parse_qsl(urlsplit(response.json()['url']).query))
        assert self.query['code_challenge_method'] == 'S256'
        assert self.query['response_type'] == 'code' and self.query['response_mode'] == 'fragment'
        return {'state': self.query['state'], 'code': 'single-use-code', 'iss': ISSUER}


@pytest.fixture
def idp(client, monkeypatch, key):
    for name, value in PROVIDER.items():
        monkeypatch.setenv('REGISTRY_OIDC_' + name, value)
    accounts.configure(app)
    provider = IdP(key)
    original = accounts.OAuth2Client
    monkeypatch.setattr(accounts, 'OAuth2Client', lambda *a, **kw: original(
        *a, transport=httpx2.MockTransport(provider), **kw))
    return provider


CALLBACK = ROOT + '/oidc/callback'


def test_oidc_session_and_binding(client, idp, monkeypatch):
    c = client
    assert c.get(ROOT + '/options').json() == {'open_signup': True, 'oidc': True}
    local = bearer(c.post(ROOT + '/register', json=LOCAL))
    assert c.post(ROOT + '/oidc/start', json={'namespace': 'alice'}).status_code == 409
    assert c.post(CALLBACK, json=idp.start(c)).status_code == 403
    response = c.post(CALLBACK, json=idp.start(c, namespace='bob'))
    session = bearer(response)
    assert not any(x in response.text for x in ('test-secret', 'provider-only', 'never-persist', 'single-use-code'))
    me = c.get('/v1/me', headers=session).json()
    assert me['scope'] == 'owner' and me['namespace'] == 'bob'
    assert me['user'] != c.get('/v1/me', headers=local).json()['user']
    assert c.post(ROOT + '/logout', headers=session, json={}).json() == {'revoked': True}
    assert c.post(CALLBACK, json=idp.start(c, namespace='other')).status_code == 409
    pending = idp.start(c, namespace='charlie')
    monkeypatch.setenv('REGISTRY_OPEN_SIGNUP', '0')
    accounts.configure(app)
    idp.overrides = {'sub': 'person-2'}
    assert c.post(CALLBACK, json=pending).status_code == 403
    assert c.post(ROOT + '/oidc/start', json={'namespace': 'charlie'}).status_code == 403
    assert c.post(CALLBACK, json=idp.start(c)).status_code == 403
    idp.overrides = {}
    again = bearer(c.post(CALLBACK, json=idp.start(c)))
    assert c.get('/v1/me', headers=again).json()['user'] == me['user']
    with app.state.db.session() as s:
        user = s.get(User, me['user'])
        assert (user.issuer, user.subject) == (ISSUER, 'person-1')
        assert not s.get(Namespace, 'charlie') and not s.get(Namespace, 'other')


def test_oidc_one_use_and_browser(client, idp):
    c = client
    body = idp.start(c, namespace='bob')
    saved = c.cookies[accounts.COOKIE]
    for change in ({'state': 'A' * 43}, {'iss': 'https://other.test'}):
        assert c.post(CALLBACK, json={**body, **change}).status_code == 400
    assert c.post(CALLBACK, headers={'Origin': 'https://other.test'}, json=body).status_code == 403
    c.cookies.clear()
    assert c.post(CALLBACK, json=body).status_code == 400
    c.cookies.set(accounts.COOKIE, saved, domain='workshop.test')
    assert idp.exchanges == 0
    assert c.post(CALLBACK, json=body).status_code == 200
    assert accounts.COOKIE not in c.cookies
    c.cookies.set(accounts.COOKIE, saved, domain='workshop.test')
    assert c.post(CALLBACK, json=body).status_code == 400
    expired = idp.start(c)
    with app.state.db.session(write=True) as s:
        s.scalar(select(accounts.Flow)).expires = 0
    assert c.post(CALLBACK, json=expired).status_code == 400
    assert idp.exchanges == 1


@pytest.mark.parametrize('claims', [{'nonce': 'invalid'}, {'iss': 'https://other.test'}, {'exp': 1},
                                    {'aud': 'someone-else', 'azp': 'workshop'}, {'azp': 'wrong'}, {'sub': ''}])
def test_oidc_bad_claims(client, idp, claims):
    idp.overrides = claims
    body = idp.start(client, namespace='bob')
    assert client.post(CALLBACK, json=body).status_code == 401
    assert client.post(CALLBACK, json=body).status_code == 400
    with app.state.db.session() as s:
        assert not s.get(Namespace, 'bob')


def test_oidc_bad_signature(client, idp):
    idp.signer = RSAKey.generate_key()
    result = client.post(CALLBACK, json=idp.start(client, namespace='bob'))
    assert result.status_code == 401 and 'single-use-code' not in result.text


def test_oidc_metadata(client, idp):
    for key, value in (('issuer', 'https://other.test'), ('code_challenge_methods_supported', ['plain']),
                       ('token_endpoint', 'http://issuer.test/token')):
        original = idp.meta[key]
        idp.meta[key] = value
        assert client.post(ROOT + '/oidc/start', json={}).status_code == 502
        idp.meta[key] = original
    assert idp.exchanges == 0


@pytest.mark.skipif(os.getenv('REGISTRY_TEST_BROWSER') != '1', reason='opt-in Chromium test')
def test_browser(client, idp):
    from playwright.sync_api import sync_playwright

    logouts, errors = [], []

    def handle(route):
        req = route.request
        if req.url.startswith(ISSUER + '/authorize?'):
            idp.query = dict(parse_qsl(urlsplit(req.url).query))
            fragment = urlencode({'state': idp.query['state'], 'code': 'single-use-code', 'iss': ISSUER})
            route.fulfill(content_type='text/html', body=f'<script>location.replace("{ORIGIN}/#{fragment}")</script>')
            return
        assert req.url.startswith(ORIGIN + '/')
        client.cookies.clear()  # Only Chromium, not TestClient, manages the flow cookie.
        response = client.request(req.method, req.url, headers=req.all_headers(), content=req.post_data_buffer)
        if req.url.endswith('/accounts/logout'):
            logouts.append(response.json())
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM'))
        page = browser.new_page(viewport={'width': 390, 'height': 860})
        page.set_default_timeout(5000)
        page.on('pageerror', lambda err: errors.append(str(err)))
        page.on('dialog', lambda d: d.accept())
        page.route('**/*', handle)
        page.goto(ORIGIN)
        account = page.locator('#account button')
        submit = page.locator('dialog button[type=submit]')
        account.click()
        page.get_by_placeholder('访问令牌').fill('fake-admin')
        submit.click()
        account.filter(has_text='站点管理员').click()
        assert not logouts
        for mode in ('注册', '密码登录'):
            account.filter(has_text='登录').click()
            page.get_by_role('button', name=mode, exact=True).click()
            page.get_by_placeholder('作者命名空间').fill('alice')
            page.get_by_placeholder('密码', exact=True).fill(LOCAL['password'])
            if mode == '注册':
                page.get_by_placeholder('确认密码').fill(LOCAL['password'])
            assert page.locator('dialog').evaluate('d => d.scrollWidth <= d.clientWidth')
            submit.click()
            account.filter(has_text='alice').click()
        account.filter(has_text='登录').click()
        page.get_by_role('button', name='注册', exact=True).click()
        page.get_by_placeholder('作者命名空间').fill('bob')
        page.get_by_role('button', name='仅用命名空间和第三方账号注册').click()
        account.filter(has_text='bob').wait_for()
        assert page.url == ORIGIN + '/'
        assert page.evaluate('!localStorage.length && !sessionStorage.length && !document.cookie')
        account.click()
        account.filter(has_text='登录').wait_for()
        assert logouts == [{'revoked': True}] * 3
        assert not errors, errors
        browser.close()
