from dataclasses import dataclass
from typing import Any, Literal

from fastapi import FastAPI, Request

from meanwhile.apps.core import MeanwhileError
from meanwhile.contracts import ErrorCode


@dataclass(frozen=True)
class Policy:
    scope: str
    feature: str | None
    change_topic: str | None
    require_confirmation: bool


def policy(
    *,
    scope: Literal['public', 'session', 'game', 'manage', 'author', 'collab', 'system'],
    feature: str | None = None,
    change_topic: str | None = None,
    require_confirmation: bool = False,
) -> Any:
    def mark(endpoint):
        endpoint.policy = Policy(scope, feature, change_topic, require_confirmation)
        return endpoint
    return mark


def accept_tokens(*kinds: Literal['game', 'manage', 'author', 'collab']):
    """Explicit exceptions for identity reads and bearer-bound continuations."""
    def mark(endpoint):
        endpoint.allowed_tokens = frozenset(kinds)
        return endpoint
    return mark


def audit_route_policies(app: FastAPI):
    def audit(routes, prefix=''):
        for route in routes:
            if hasattr(route, 'original_router'):
                audit(route.original_router.routes, prefix + route.include_context.prefix)
                continue
            path = prefix + getattr(route, 'path', '')
            if hasattr(route, 'routes'):
                audit(route.routes, path)
            if path == '/api/v2' or path.startswith('/api/v2/'):
                rule = getattr(getattr(route, 'endpoint', None), 'policy', None)
                if not isinstance(rule, Policy) or rule.scope not in {
                    'public', 'session', 'game', 'manage', 'author', 'collab', 'system',
                }:
                    raise RuntimeError(f'missing or invalid policy for {path}')
    audit(app.routes)


def authorize(request: Request):
    rule = getattr(request.scope['endpoint'], 'policy', None)
    if not rule:
        raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'missing policy')
    state = request.app.state
    if rule.feature and rule.feature not in state.features:
        raise MeanwhileError(ErrorCode.NOT_FOUND, 'feature unavailable')
    request.state.policy = rule
    if rule.scope == 'public':
        return
    p = state.accounts.authenticate(request.headers.get('authorization', ''))
    allowed = p.kind == rule.scope or (p.kind == 'session' and rule.scope != 'system')
    if not allowed and p.kind not in getattr(request.scope['endpoint'], 'allowed_tokens', ()):
        raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'insufficient scope', context={'forbidden': True})
    request.state.principal = p
