"""Story identity HTTP contract. Only the login boundary knows the deployment mode."""

from collections import OrderedDict
import hashlib
from ipaddress import ip_address
import os
from threading import Lock
import time
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool

import user_scope


class Input(BaseModel, extra='forbid', hide_input_in_errors=True, strict=True):
    pass


class Local(Input):
    cli: bool = False


class Login(Input):
    login: str = Field(max_length=128)
    password: str = Field(max_length=256)


class Registration(Login):
    display_name: str | None = Field(None, max_length=100)


class Activation(Input):
    code: str = Field(max_length=256)
    password: str = Field(max_length=256)


class Password(Input):
    old_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class Verification(Input):
    confirm: StrictBool
    password: str | None = Field(None, max_length=256)


class Token(Verification):
    kind: Literal['game', 'author', 'manage']
    label: str = Field(min_length=1, max_length=100)
    expires_at: int


class Invite(Input):
    login: str = Field(max_length=64)
    display_name: str | None = Field(None, max_length=100)


class Status(Input):
    status: Literal['active', 'disabled']


class Preferences(Input):
    version: int = Field(ge=0)
    data: dict[str, Any]


class RateLimit:
    """Bounded per-source and per-subject counters. Never retain untrusted plaintext."""

    def __init__(self):
        self.windows = OrderedDict()
        self.lock = Lock()

    def check(self, request, kind, subject=None):
        source = request.client.host if request.client else 'unknown'
        window = int(time.monotonic() / 60)
        keys = [(('source', kind, source), 600 if kind == 'local' else 60)]
        if subject is not None:
            digest = hashlib.sha256(subject.encode()).digest()
            keys.append((('subject', kind, digest), 12))
        with self.lock:
            for key, limit in keys:
                previous, count = self.windows.get(key, (window, 0))
                count = count + 1 if previous == window else 1
                self.windows[key] = (window, count)
                self.windows.move_to_end(key)
                if len(self.windows) > 8192:
                    self.windows.popitem(last=False)
                if count > limit:
                    raise HTTPException(429, '请求过于频繁，请稍后再试')


def _local_request(request: Request):
    headers = request.headers
    try:
        loopback = request.client and ip_address(request.client.host).is_loopback
    except ValueError:
        loopback = False
    # The ASGI server must run without ProxyHeadersMiddleware.
    server = request.scope.get('server')
    port = server[1] if server else int(os.getenv('STORY_PORT', '8765'))
    hosts = {'localhost', '127.0.0.1', '[::1]'}
    allowed = {f'{host}:{port}' for host in hosts}
    if port == 80:
        allowed.update(hosts)
    host = headers.get('host', '').lower()
    browser = 'origin' in headers or any(k.startswith('sec-fetch-') for k in headers)
    if (not loopback or request.method != 'POST' or host not in allowed
            or len(headers.getlist('host')) != 1
            or any(k in ('forwarded', 'via') or k.startswith('x-forwarded-') for k in headers)
            or headers.get('content-type', '').partition(';')[0].lower().strip() != 'application/json'
            or browser and (headers.getlist('origin') != [f'{request.url.scheme}://{host}']
                            or headers.getlist('sec-fetch-site') != ['same-origin'])):
        raise HTTPException(403, '仅允许本机直连和同源请求')
    request.app.state.rate.check(request, 'local')


def verify(request: Request, body):
    scope = user_scope.current()
    if not body.confirm:
        raise HTTPException(403, '需要明确确认')
    if scope.principal.login_method == 'local':
        _local_request(request)
    else:
        request.app.state.rate.check(request, 'verify', scope.user_id)
        scope.accounts.verify(scope.principal, body.password or '')


def router(accounts, features):
    api = APIRouter(tags=['identity'])
    local = accounts.mode == 'single'
    registration = accounts.open_signup

    @api.get('/auth/config')
    def config():
        return dict(mode=accounts.mode, local=local, registration=registration,
                    methods=['local'] if local else ['password'], features=sorted(features))

    @api.post('/auth/local')
    def local_login(request: Request, body: Local):
        if not local or 'authorization' in request.headers:
            raise HTTPException(403, '本机登录不可用')
        _local_request(request)
        return accounts.local(ttl=300 if body.cli else 28800)

    @api.post('/auth/login')
    def login(request: Request, body: Login):
        if local:
            raise HTTPException(403, '请使用本机登录')
        request.app.state.rate.check(request, 'login', body.login.lower())
        return accounts.login(body.login, body.password)

    @api.post('/auth/register')
    def register(request: Request, body: Registration):
        if not registration:
            raise HTTPException(403, '未开放注册')
        request.app.state.rate.check(request, 'register')
        return accounts.register(**body.model_dump())

    @api.post('/auth/activate')
    def activate(request: Request, body: Activation):
        if local:
            raise HTTPException(403, '未开放账号激活')
        request.app.state.rate.check(request, 'activate', body.code)
        return accounts.activate(body.code, body.password)

    def principal():
        return user_scope.current().principal

    @api.get('/me')
    def me():
        p = principal()
        return dict(deployment_id=p.deployment_id, user_id=p.user_id, role=p.role, login=p.login,
                    display_name=p.display_name, login_method=p.login_method, credential_id=p.credential_id,
                    credential_kind=p.kind, expires_at=p.expires_at)

    @api.post('/auth/logout')
    def logout():
        accounts.logout(principal())
        return {'revoked': True}

    @api.post('/me/password')
    def password(request: Request, body: Password):
        request.app.state.rate.check(request, 'verify', principal().user_id)
        accounts.change_password(principal(), body.old_password, body.new_password)
        return {'revoked': True}

    @api.get('/me/tokens')
    def tokens():
        return {'items': accounts.tokens(principal())}

    @api.post('/me/tokens')
    def issue(request: Request, body: Token):
        verify(request, body)
        return accounts.issue(principal(), body.kind, body.label, body.expires_at)

    @api.delete('/me/tokens/{token_id}')
    def revoke(token_id: str):
        accounts.revoke(principal(), token_id)
        return {'revoked': True}

    @api.get('/me/preferences')
    def preferences():
        return accounts.preferences(principal())

    @api.put('/me/preferences')
    def update_preferences(body: Preferences):
        return accounts.update_preferences(principal(), body.version, body.data)

    @api.get('/admin/users')
    def users():
        return {'items': accounts.users(principal())}

    @api.post('/admin/users')
    def invite(body: Invite):
        if local:
            raise HTTPException(403, '单用户模式不能创建其他账号')
        return accounts.invite(principal(), body.login, body.display_name)

    @api.patch('/admin/users/{user_id}')
    def status(user_id: str, body: Status):
        accounts.set_status(principal(), user_id, body.status)
        return {'id': user_id, 'status': body.status}

    @api.post('/admin/users/{user_id}/activation')
    def reissue(user_id: str):
        return accounts.invitation(principal(), user_id)

    @api.delete('/admin/users/{user_id}/activation')
    def cancel(user_id: str):
        accounts.invitation(principal(), user_id, revoke=True)
        return {'revoked': True}

    return api
