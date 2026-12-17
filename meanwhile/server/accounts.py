"""Instance-local account registry. Persist only hashes of bearer credentials."""
from dataclasses import dataclass
import json
from pathlib import Path
from time import time
from typing import Literal
from uuid import uuid4

from meanwhile.apps.core import MeanwhileError, digest
from meanwhile.apps.core.local import folder, publish
from meanwhile.apps.core.workspace import canonical
from meanwhile.contracts import ErrorCode
from meanwhile.contracts.protocol import DTO, U64

from .account_secrets import digest as fingerprint, encode_password, matches, secret


class Login(DTO):
    login: str = 'local'
    password: str = ''


class Issue(DTO):
    expected_rev: U64
    kind: Literal['game', 'manage', 'author', 'collab']
    label: str = ''


class Revoke(DTO):
    expected_rev: U64
    id: str


@dataclass(frozen=True)
class Principal:
    user_id: str
    kind: str
    token_id: str
    epoch: int


def denied():
    return MeanwhileError(ErrorCode.UNAUTHORIZED, 'invalid credentials')


class Accounts:
    def __init__(self, root: Path, mode: str, users: dict[str, str]):
        if mode not in ('single', 'multi'):
            raise ValueError('invalid account mode')
        self.root, self.mode = root, mode
        self.users = {login: encode_password(password) for login, password in users.items()}

    def path(self, uid):
        return folder(self.root, uid) / 'credentials.json'

    def read(self, uid):
        path = self.path(uid)
        if not path.is_file():
            return {'revision': 0, 'epoch': 1, 'tokens': {}}
        return json.loads(path.read_bytes())

    def verify(self, body: Login, *, local: bool) -> Principal:
        allow_local = (local and self.mode == 'single' and not self.users and body.login == 'local')
        if not allow_local and not matches(self.users.get(body.login), body.password):
            raise denied()
        uid = digest(body.login)[7:]
        return Principal(uid, 'login', '', self.read(uid)['epoch'])

    def authenticate(self, bearer: str) -> Principal:
        uid, _, raw = bearer.removeprefix('Bearer ').partition('.')
        if not bearer.startswith('Bearer ') or len(uid) != 64 or not fingerprint(raw):
            raise denied()
        db = self.read(uid)
        token = db['tokens'].get(fingerprint(raw))
        if not token or token['expires_at'] <= time():
            raise denied()
        return Principal(uid, token['kind'], token['id'], db['epoch'])

    def current(self, p: Principal, uid: str, epoch: int) -> bool:
        db = self.read(uid)
        return (p.user_id == uid and db['epoch'] == epoch and (p.kind == 'login' or any(
            t['id'] == p.token_id and t['expires_at'] > time() for t in db['tokens'].values())))

    def list(self, p: Principal) -> dict:
        db = self.read(p.user_id)
        return {'revision': db['revision'], 'tokens': [t for t in db['tokens'].values()
                                                      if t['kind'] != 'session' and t['expires_at'] > time()]}

    def change(self, p: Principal, body: Issue | Revoke | None) -> dict:
        db = self.read(p.user_id)
        if body and body.expected_rev != db['revision']:
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'credentials changed')
        tokens = db['tokens'] = {k: t for k, t in db['tokens'].items() if t['expires_at'] > time()}
        result = {}
        if p.kind == 'login' or isinstance(body, Issue):
            kind = body.kind if body else 'session'
            raw = secret()
            record = {'id': uuid4().hex, 'kind': kind, 'label': body.label if body else '',
                      'expires_at': int(time()) + (86400 if not body else 30 * 86400)}
            tokens[fingerprint(raw)] = record
            result = {**record, 'token': p.user_id + '.' + raw}
        else:
            target = body.id if body else p.token_id
            key = next((k for k, t in tokens.items() if t['id'] == target), None)
            if key is None:
                raise MeanwhileError(ErrorCode.NOT_FOUND, 'unknown credential')
            del tokens[key]
            db['epoch'] += 1
        db['revision'] += 1
        publish(self.path(p.user_id), canonical(db))
        return {**result, 'revision': db['revision']}
