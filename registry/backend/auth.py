import secrets
import time
from dataclasses import asdict, dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select

from .db import Audit, Namespace, Token, User
from .validation import sha

router = APIRouter(prefix='/v1')
Name = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]{0,63}$')]
RESERVED = frozenset({'official', 'registry', 'admin', 'core'})


class Body(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    @field_validator('*')
    @classmethod
    def text_only(cls, value):
        if isinstance(value, str):
            value.encode('utf-8')
            if '\x00' in value:
                raise ValueError('不支持空字符')
        return value


@dataclass(frozen=True)
class Identity:
    user: int
    scope: str
    namespace: str | None = None
    token_id: int | None = None

    def publish(self, namespace):
        if self.scope != 'admin' and (self.scope == 'read' or self.namespace != namespace):
            raise HTTPException(403, '无该命名空间的发布权限')

    def manager(self, namespace):
        if self.scope != 'admin' and (self.scope != 'owner' or self.namespace != namespace):
            raise HTTPException(403, '无令牌管理权限')


def identify(request, session):
    state = request.app.state
    scheme, _, value = request.headers.get('authorization', '').partition(' ')
    if scheme.lower() == 'bearer' and value:
        digest = sha(value.encode())
        if state.admin_hash and secrets.compare_digest(digest, state.admin_hash):
            return Identity(state.db.admin_id, 'admin')
        token = session.scalar(select(Token).where(Token.digest == digest, ~Token.revoked,
                                                   Token.expires > int(time.time())))
        if token and session.get(Namespace, token.namespace).owner == token.user:
            return Identity(token.user, token.scope, token.namespace, token.id)
    raise HTTPException(401, '需要有效的访问令牌', headers={'WWW-Authenticate': 'Bearer'})


def signed_in(request: Request):
    with request.app.state.db.session() as session:
        return identify(request, session)


Actor = Annotated[Identity, Depends(signed_in)]


def reader(request: Request):
    if request.app.state.private:
        signed_in(request)


def admin(actor: Actor):
    if actor.scope != 'admin':
        raise HTTPException(403, '需要站点管理员权限')
    return actor


Admin = Annotated[Identity, Depends(admin)]


@router.get('/me')
def me(actor: Actor):
    return asdict(actor)


class Issue(Body):
    namespace: Name
    scope: Literal['owner', 'publish', 'read']
    days: int = Field(default=30, ge=1, le=365)


def issue_token(s, space, scope, seconds):
    value = 'mw_' + secrets.token_urlsafe(32)
    token = Token(digest=sha(value.encode()), user=space.owner, namespace=space.name,
                  scope=scope, expires=int(time.time()) + seconds)
    s.add(token)
    s.flush()
    return {'id': token.id, 'token': value, 'expires': token.expires}


@router.post('/tokens')
def issue(request: Request, actor: Actor, body: Issue):
    with request.app.state.db.session(write=True) as s:
        actor = identify(request, s)
        actor.manager(body.namespace)
        space = s.get(Namespace, body.namespace)
        if body.scope == 'owner' and actor.scope != 'admin':
            raise HTTPException(403, '仅管理员能签发所有者令牌')
        if not space:
            if body.namespace in RESERVED:
                raise HTTPException(403, '保留命名空间')
            owner = User(issuer='invite', subject=body.namespace)
            s.add(owner)
            s.flush()
            space = Namespace(name=body.namespace, owner=owner.id)
            s.add(space)
            s.flush()
        if space.owner == request.app.state.db.admin_id:
            raise HTTPException(403, '站点持有的命名空间不可转让')
        result = issue_token(s, space, body.scope, 86400 * body.days)
        s.add(Audit(user=actor.user, action='issue', target=f"{space.name}:{result['id']}:{body.scope}"))
        return result


@router.get('/tokens')
def tokens(request: Request, actor: Actor, before: int | None = None):
    actor.manager(actor.namespace)
    query = select(Token).order_by(Token.id.desc()).limit(50)
    if actor.namespace:
        query = query.filter_by(namespace=actor.namespace)
    if before:
        query = query.where(Token.id < before)
    with request.app.state.db.session() as s:
        return {'items': [{'id': t.id, 'namespace': t.namespace, 'scope': t.scope,
                               'expires': t.expires, 'revoked': t.revoked} for t in s.scalars(query)]}


@router.delete('/tokens/{token_id}')
def revoke(request: Request, actor: Actor, token_id: int):
    with request.app.state.db.session(write=True) as s:
        actor = identify(request, s)
        token = s.get(Token, token_id)
        if not token:
            raise HTTPException(404, '令牌不存在')
        actor.manager(token.namespace)
        if not token.revoked:
            token.revoked = True
            s.add(Audit(user=actor.user, action='revoke', target=str(token.id)))
        return {'revoked': True}
