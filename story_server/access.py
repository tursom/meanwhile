"""Fail-closed API policy and post-commit change notifications."""

from dataclasses import dataclass
from functools import lru_cache
from starlette.routing import compile_path


@dataclass(frozen=True)
class Policy:
    allowed: frozenset[str]
    change: bool = False

    def permits(self, p):
        return p.kind in self.allowed or ('admin' in self.allowed and p.kind == 'session' and p.role == 'admin')


_rules = []
PUBLIC = Policy(frozenset())
SESSION = 'session'
MANAGE = 'session manage'
GAME = 'session game'
BRANCH = '/saves/{name}/branches/{branch}'
SAVE = '/saves/{name}'
EXPORT = '/saves/{name}/nodes/{node}/characters/{who}/export/'


def _allow(method, kinds, *paths, change=False):
    policy = Policy(frozenset(kinds.split()), change) if kinds else PUBLIC
    for path in paths:
        _rules.append((method, compile_path('/api/v1' + path)[0], policy))


_allow('GET', '', '/auth/config')
_allow('POST', '', '/auth/local', '/auth/register', '/auth/activate', '/auth/login')
_allow('GET', 'session game author manage', '/me')
_allow('GET', SESSION, '/events', '/me/preferences', '/me/tokens', BRANCH + '/studio',
       BRANCH + '/studio/graph', BRANCH + '/studio/receipts/{request_id}')
_allow('POST', SESSION, '/auth/logout', '/me/password', '/me/tokens', BRANCH + '/studio/preview',
       BRANCH + '/author/confirm', BRANCH + '/assist', BRANCH + '/turn-executions/confirm')
_allow('POST', SESSION, BRANCH + '/turn-executions', change=True)
_allow('PUT', SESSION, '/me/preferences', change=True)
_allow('DELETE', SESSION, '/me/tokens/{token_id}')
_allow('GET', 'admin', '/admin/users', '/system/status')
_allow('POST', 'admin', '/admin/users', '/admin/users/{user_id}/activation')
_allow('DELETE', 'admin', '/admin/users/{user_id}/activation')
_allow('PATCH', 'admin', '/admin/users/{user_id}')
_allow('GET', 'session game manage', '/saves')
_allow('GET', GAME, BRANCH + '/context', BRANCH + '/guide')
_allow('POST', GAME, BRANCH + '/query', BRANCH + '/turns/verify')
_allow('POST', GAME, BRANCH + '/turns', change=True)
_allow('GET', 'session game author', BRANCH + '/author/history')
_allow('POST', 'session game author', BRANCH + '/author/preview')
_allow('POST', 'session author', BRANCH + '/author/apply', change=True)
_allow('GET', MANAGE, '/overview', '/catalog/inspect', '/resources', '/stories', '/stories/{story_id}/form',
       '/stories/{story_id}/casting', '/casting-presets', SAVE, SAVE + '/nodes/{node_id}', SAVE + '/diff',
       SAVE + '/timeline', SAVE + '/maintenance', SAVE + '/maintenance/source')
_allow('POST', MANAGE, '/stories/{story_id}/casting/preview', '/resources/{package_id}/validate',
       EXPORT + 'options', EXPORT + 'preview', EXPORT + 'target')
_allow('POST', MANAGE, '/saves/new', '/resources', '/casting-presets', EXPORT + 'apply', change=True)
_allow('PUT', MANAGE, '/resources/{package_id}', change=True)
_allow('DELETE', MANAGE, SAVE, '/casting-presets/{name}', '/resources/{package_id}', change=True)
_allow('POST', MANAGE, *(SAVE + '/' + op for op in ('switch', 'checkout', 'fork', 'tag', 'undo', 'copy', 'control')),
       change=True)
_allow('POST', MANAGE, *(BRANCH + '/maintenance/' + op for op in ('archive', 'restore', 'visit', 'depart')),
       change=True)
_allow('GET', MANAGE, '/workshop/profiles', '/workshop/profiles/{profile_id}/transfer',
       '/workshop/operations/{plan_id}', '/workshop/trust')
_allow('POST', MANAGE, '/workshop/local/preview', '/workshop/transfer/preview',
       '/workshop/trust/history', '/workshop/plans')
_allow('POST', MANAGE, '/workshop/plans/{plan_id}/apply', '/workshop/trust', change=True)


@lru_cache(maxsize=512)
def policy_for(method, path):
    for verb, pattern, policy in _rules:
        if method == verb and pattern.fullmatch(path):
            return policy
    return None


def methods_for(path):
    return sorted({verb for verb, pattern, _ in _rules if pattern.fullmatch(path)})
