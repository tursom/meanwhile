"""Workshop sign-in. Only the short OIDC handshake uses a browser cookie."""

import os
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import BoundedSemaphore
from urllib.parse import urlsplit

import httpx2
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from authlib.common.errors import AuthlibBaseError
from authlib.integrations.httpx_client import OAuth2Client
from authlib.oidc.core import CodeIDToken
from fastapi import APIRouter, HTTPException, Request, Response
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet
from pydantic import Field, SecretStr, field_validator
from sqlalchemy import ForeignKey, delete, select
from sqlalchemy.orm import Mapped, mapped_column

from .auth import RESERVED, Body, Name, identify, issue_token
from .db import Audit, Base, Namespace, Token, User
from .validation import sha

router = APIRouter(prefix='/v1/accounts')
SESSION_SECONDS = 8 * 3600
FLOW_SECONDS = 300
COOKIE = '__Host-mw-oidc'
PROVIDER_ERRORS = (httpx2.HTTPError, httpx2.InvalidURL, AuthlibBaseError, JoseError,
                   LookupError, ValueError, TypeError, OverflowError)
hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)
hash_slots = BoundedSemaphore(2)


class Password(Base):
    __tablename__ = 'account_passwords'
    user: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    encoded: Mapped[str]


class LoginSession(Base):
    __tablename__ = 'account_sessions'
    token: Mapped[int] = mapped_column(ForeignKey('tokens.id'), primary_key=True)


class Flow(Base):
    __tablename__ = 'account_oidc_flows'
    digest: Mapped[str] = mapped_column(primary_key=True)
    nonce: Mapped[str]
    namespace: Mapped[str | None]
    expires: Mapped[int] = mapped_column(index=True)


@dataclass(frozen=True)
class Provider:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str


def _https(url):
    parts = urlsplit(url)
    if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
            or '#' in url or '\\' in url or not url.isascii() or not url.isprintable() or ' ' in url):
        raise ValueError('需要不含凭据和片段的 HTTPS 地址')
    return url


def configure(app):
    """Import this module before Database.initialize() so Base includes our tables."""
    signup = os.getenv('REGISTRY_OPEN_SIGNUP', '0')
    if signup not in ('0', '1'):
        raise ValueError('REGISTRY_OPEN_SIGNUP must be 0 or 1')
    app.state.open_signup = signup == '1'
    app.state.oidc = None
    values = [os.getenv('REGISTRY_OIDC_' + name, '') for name in
              ('ISSUER', 'CLIENT_ID', 'CLIENT_SECRET', 'REDIRECT_URI')]
    if any(values):
        if not all(v.strip() for v in values):
            raise ValueError('Incomplete REGISTRY_OIDC configuration')
        provider = Provider(*values)
        if ('?' in _https(provider.issuer) or len(provider.issuer) > 1024
                or '?' in _https(provider.redirect_uri) or urlsplit(provider.redirect_uri).path != '/'):
            raise ValueError('Invalid REGISTRY_OIDC_ISSUER or REGISTRY_OIDC_REDIRECT_URI')
        app.state.oidc = provider


@router.get('/options')
def options(request: Request):
    state = request.app.state
    return {'open_signup': state.open_signup, 'oidc': state.oidc is not None}


def _available(state, s, namespace):
    if not state.open_signup:
        raise HTTPException(403, '本站未开放注册')
    if namespace in RESERVED:
        raise HTTPException(403, '保留命名空间')
    if s.get(Namespace, namespace):
        raise HTTPException(409, '该命名空间已被使用')


def _create(state, s, namespace, issuer, subject):
    # Check again under the same site lock used by admin invites and publication.
    _available(state, s, namespace)
    user = User(issuer=issuer, subject=subject)
    s.add(user)
    s.flush()
    space = Namespace(name=namespace, owner=user.id)
    s.add(space)
    s.flush()
    s.add(Audit(user=user.id, action='register', target=namespace))
    return space


def _login(s, space):
    result = issue_token(s, space, 'owner', SESSION_SECONDS)
    s.add(LoginSession(token=result['id']))
    s.add(Audit(user=space.owner, action='login', target=str(result['id'])))
    return result


class Credentials(Body):
    namespace: Name
    password: SecretStr

    @field_validator('password')
    @classmethod
    def validate_password(cls, value):
        raw = value.get_secret_value()
        if not 12 <= len(raw) <= 256 or not raw.strip() or '\x00' in raw:
            raise ValueError('密码须为 12 至 256 个字符，不能全为空白或包含空字符')
        raw.encode('utf-8')
        return value


@contextmanager
def _hash_slot():
    if not hash_slots.acquire(blocking=False):
        raise HTTPException(429, '登录请求过多，请稍后重试', headers={'Retry-After': '2'})
    try:
        yield
    finally:
        hash_slots.release()


@router.post('/register')
def register(request: Request, body: Credentials):
    state = request.app.state
    with state.db.session() as s:
        _available(state, s, body.namespace)
    with _hash_slot():
        encoded = hasher.hash(body.password.get_secret_value())
    with state.db.session(write=True) as s:
        space = _create(state, s, body.namespace, 'password', body.namespace)
        s.add(Password(user=space.owner, encoded=encoded))
        return _login(s, space)


@router.post('/login')
def login(request: Request, body: Credentials):
    db = request.app.state.db
    with db.session() as s:
        password = s.scalar(select(Password).join(User).filter(
            User.issuer == 'password', User.subject == body.namespace))
    invalid = HTTPException(401, '命名空间或密码不正确')
    raw = body.password.get_secret_value()
    with _hash_slot():
        if not password:
            hasher.hash(raw)  # Same Argon2 cost for missing and non-password accounts.
            raise invalid
        try:
            hasher.verify(password.encoded, raw)
        except (VerificationError, InvalidHashError):
            raise invalid from None
    with db.session(write=True) as s:
        space = s.get(Namespace, body.namespace)
        current = s.get(Password, password.user)
        if not space or space.owner != password.user or not current or current.encoded != password.encoded:
            raise invalid
        return _login(s, space)


@router.post('/logout')
def logout(request: Request):
    with request.app.state.db.session(write=True) as s:
        actor = identify(request, s)
        if actor.token_id is None or not s.get(LoginSession, actor.token_id):
            return {'revoked': False}
        s.get(Token, actor.token_id).revoked = True
        s.add(Audit(user=actor.user, action='logout', target=str(actor.token_id)))
        return {'revoked': True}


class Start(Body):
    namespace: Name | None = None  # Absent = login only. Never take a name from claims.


class Callback(Body):
    state: str = Field(pattern=r'^[a-zA-Z0-9_-]{43}$')
    code: SecretStr = Field(min_length=1, max_length=8192)
    iss: str | None = Field(default=None, max_length=1024)


def _provider(request):
    provider = request.app.state.oidc
    if not provider:
        raise HTTPException(404, '第三方登录未启用')
    if request.headers.get('origin') != provider.redirect_uri[:-1]:
        raise HTTPException(403, '请从本站发起登录')
    return provider


def _client(provider):
    return OAuth2Client(provider.client_id, provider.client_secret, scope='openid',
                        redirect_uri=provider.redirect_uri, code_challenge_method='S256',
                        timeout=5, follow_redirects=False, trust_env=False)


def _get(client, url):
    # In particular, never forward the access token to jwks_uri.
    response = client.request('GET', _https(url), withhold_token=True)
    response.raise_for_status()
    return response.json()


def _discovery(client, provider):
    meta = _get(client, provider.issuer.rstrip('/') + '/.well-known/openid-configuration')
    if (meta['issuer'] != provider.issuer or 'S256' not in meta['code_challenge_methods_supported']
            or 'RS256' not in meta['id_token_signing_alg_values_supported']
            or 'fragment' not in meta.get('response_modes_supported', ['query', 'fragment'])):
        raise ValueError('Unsupported OIDC metadata')
    for key in ('authorization_endpoint', 'token_endpoint', 'jwks_uri'):
        _https(meta[key])
    return meta


def _binding(provider, state, cookie):
    parts = (provider.issuer, provider.client_id, provider.redirect_uri, state, cookie)
    return sha('\0'.join(parts).encode())


@router.post('/oidc/start')
def start(request: Request, response: Response, body: Start):
    provider = _provider(request)
    site = request.app.state
    if body.namespace:
        with site.db.session() as s:
            _available(site, s, body.namespace)
    cookie, state, nonce = (secrets.token_urlsafe(32) for _ in range(3))
    try:
        with _client(provider) as client:
            meta = _discovery(client, provider)
            url, _ = client.create_authorization_url(
                meta['authorization_endpoint'], state=state, nonce=nonce, response_mode='fragment',
                code_verifier=sha(cookie.encode()))
    except PROVIDER_ERRORS:
        raise HTTPException(502, '第三方登录暂不可用') from None
    with site.db.session(write=True) as s:
        now = int(time.time())
        s.execute(delete(Flow).where(Flow.expires <= now))
        s.add(Flow(digest=_binding(provider, state, cookie), nonce=nonce,
                   namespace=body.namespace, expires=now + FLOW_SECONDS))
    response.set_cookie(COOKIE, cookie, max_age=FLOW_SECONDS, secure=True, httponly=True, samesite='lax')
    return {'url': url}


def _subject(provider, flow, body, cookie):
    with _client(provider) as client:
        meta = _discovery(client, provider)
        if meta.get('authorization_response_iss_parameter_supported') and body.iss is None:
            raise ValueError('Missing authorization response issuer')
        client.register_compliance_hook('access_token_response', lambda response: response.raise_for_status())
        token = client.fetch_token(meta['token_endpoint'], grant_type='authorization_code',
                                   code=body.code.get_secret_value(), code_verifier=sha(cookie.encode()))
        keys = KeySet.import_key_set(_get(client, meta['jwks_uri']))
        signed = jwt.decode(token['id_token'], keys, algorithms=['RS256'])
        claims = CodeIDToken(signed.claims, signed.header, options={
            'iss': {'value': provider.issuer}, 'aud': {'value': provider.client_id},
        }, params={'client_id': provider.client_id, 'nonce': flow.nonce, 'access_token': token['access_token']})
        claims.validate()
        sub = claims['sub']
        if (claims['iss'] != provider.issuer or not isinstance(sub, str) or not sub.strip()
                or not sub.isascii() or not sub.isprintable() or len(sub) > 255):
            raise ValueError('Invalid OIDC subject')
        return sub


@router.post('/oidc/callback')
def callback(request: Request, response: Response, body: Callback):
    provider = _provider(request)
    site = request.app.state
    cookie = request.cookies.get(COOKIE, '')
    invalid = HTTPException(400, '第三方登录请求无效或已过期，请重新登录')
    if not re.fullmatch(r'[a-zA-Z0-9_-]{43}', cookie) or (body.iss is not None and body.iss != provider.issuer):
        raise invalid
    # Commit consumption before network I/O, even if the exchange subsequently fails.
    with site.db.session(write=True) as s:
        flow = s.get(Flow, _binding(provider, body.state, cookie))
        if not flow or flow.expires <= int(time.time()):
            raise invalid
        s.delete(flow)
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite='lax')
    try:
        subject = _subject(provider, flow, body, cookie)
    except PROVIDER_ERRORS:
        # Library/provider errors can include codes, provider tokens and JWT payloads.
        raise HTTPException(401, '第三方身份验证失败，请重新登录') from None
    with site.db.session(write=True) as s:
        user = s.scalar(select(User).filter_by(issuer=provider.issuer, subject=subject))
        if flow.namespace:
            if user:
                raise HTTPException(409, '该第三方账号已注册，请直接登录')
            space = _create(site, s, flow.namespace, provider.issuer, subject)
        else:
            if not user:
                raise HTTPException(403, '第三方账号尚未在本站注册')
            space = s.scalar(select(Namespace).filter_by(owner=user.id))
            if not space:
                raise HTTPException(403, '账号没有可用命名空间')
        return _login(s, space)
