"""Short-lived, instance-bound attestations for the two independent authorities."""
from base64 import urlsafe_b64encode, b64decode
from collections.abc import Callable
from dataclasses import dataclass
import hmac
import json
from time import time

from meanwhile.contracts import ErrorCode

from .workspace import MeanwhileError, canonical, digest


@dataclass(frozen=True)
class Credential:
    user_id: str
    kind: str
    token_id: str
    epoch: int


def unauthorized():
    return MeanwhileError(ErrorCode.UNAUTHORIZED, 'invalid blueprint authorization')


def fingerprint(domain, value):
    return digest(['meanwhile.v2.blueprints/' + domain + '/1', value])


class Approvals:
    def __init__(self, key: bytes, workspace: str, scopes: list[str], who: Credential,
                 current: Callable[[Credential], bool]):
        if len(key) != 32:
            raise MeanwhileError(ErrorCode.STORAGE_CORRUPT, 'invalid workspace key')
        self.key, self.who, self.current = key, who, current
        self.instance = fingerprint('instance', [workspace, sorted(scopes), who.user_id, digest(key.hex())])

    def check(self, scope: str, issuer: Credential | None = None):
        issuer = issuer or self.who
        if issuer.user_id != self.who.user_id or issuer.kind not in (scope, 'session'):
            raise unauthorized()
        if issuer.epoch != self.who.epoch or not self.current(issuer):
            raise MeanwhileError(ErrorCode.AUTH_EPOCH_EXPIRED, 'blueprint credential changed')

    def _mac(self, domain: str, payload: bytes) -> str:
        prefix = b'meanwhile.v2.blueprints/' + domain.encode() + b'/1\0'
        return hmac.digest(self.key, prefix + payload, 'sha256').hex()

    def issue(self, domain: str, claims: dict, until: int | None = None) -> tuple[str, int]:
        expires = int(time()) + 900
        if until is not None:
            expires = min(expires, until)
        info = {**claims, 'issuer': vars(self.who), 'instance': self.instance, 'expires': expires}
        self.live(info)
        payload = urlsafe_b64encode(canonical(info))
        return payload.decode() + '.' + self._mac(domain, payload), expires

    def verify(self, domain: str, proof: str) -> dict:
        # Authenticate before decoding. Only an existing, matching receipt may waive TTL.
        payload, _, signature = proof.partition('.')
        if not proof.isascii() or not hmac.compare_digest(signature, self._mac(domain, payload.encode())):
            raise unauthorized()
        info = json.loads(b64decode(payload, altchars=b'-_', validate=True))
        if info['instance'] != self.instance:
            raise unauthorized()
        issuer = Credential(**info['issuer'])
        if domain == 'selection':
            self.check('manage', issuer)
        else:
            self.check('author', issuer)
            if issuer != self.who:
                raise unauthorized()
        return info

    @staticmethod
    def live(*attestations):
        if any(info['expires'] <= time() for info in attestations):
            raise MeanwhileError(ErrorCode.AUTH_EPOCH_EXPIRED, 'blueprint authorization expired')
