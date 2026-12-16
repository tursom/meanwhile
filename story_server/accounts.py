"""Story identities. HTTP is responsible for source checks, limits and per-request reauthentication.

Offline management requires the current STORY_MODE and exclusive use of STORY_DATA_DIR.
Run ``python -m story_server.accounts --help`` for the supported commands.
"""

import json
import os
import re
import sys
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from uuid import uuid4

from .account_secrets import AccountError, encode_password, matches, secret
from .account_secrets import digest as fingerprint
from .account_store import AccountStore, audit, now, user_locks

SESSION_SECONDS = 8 * 3600
TOKEN_KINDS = ('game', 'manage', 'author')
_LOGIN = re.compile('[A-Za-z][A-Za-z0-9_]{0,63}')


@dataclass(frozen=True, slots=True)
class Principal:
    deployment_id: str
    user_id: str
    role: str
    credential_id: str
    kind: str
    auth_epoch: int
    user_epoch: int
    expires_at: int
    login_method: str
    login: str
    display_name: str


def _text(value, limit=128):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip() != ''
            and all(c.isprintable() for c in value))


def _login_key(login, *, admin=False):
    if not isinstance(login, str) or not _LOGIN.fullmatch(login):
        raise AccountError(400, 'invalid_login')
    key = login.lower()
    if key in ('system', 'all') or (not admin and key == 'admin'):
        raise AccountError(403, 'reserved_login')
    return key


def _new_user(db, login, display_name, status):
    key = _login_key(login)
    if display_name is None:
        display_name = login
    if not _text(display_name):
        raise AccountError(400, 'invalid_display_name')
    uid = uuid4().hex
    if not db.execute("""INSERT INTO users VALUES (?,?,?,?,'user',?,1,?)
                         ON CONFLICT(login_key) DO NOTHING""",
                      (uid, login, key, display_name, status, now())).rowcount:
        raise AccountError(409, 'login_taken')
    return uid


def _password(db, uid):
    row = db.execute('SELECT encoded FROM passwords WHERE user_id=?', (uid,)).fetchone()
    return row[0] if row else None


def _invalidate(db, uid):
    db.execute('UPDATE users SET user_epoch=user_epoch+1 WHERE id=?', (uid,))
    db.execute('UPDATE credentials SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL', (now(), uid))


def _replace_password(db, uid, encoded):
    db.execute('INSERT INTO passwords VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET encoded=excluded.encoded',
               (uid, encoded))
    _invalidate(db, uid)


def _issue(db, uid, method, *, kind='session', label='', expires_at=None):
    at = now()
    if expires_at is None and kind == 'session':
        expires_at = at + SESSION_SECONDS
    if type(expires_at) is not int or not at < expires_at <= 2**63 - 1:
        raise AccountError(400, 'invalid_expiry')
    if kind == 'session':
        db.execute('DELETE FROM confirmations WHERE expires_at<=?', (at,))
        db.execute("DELETE FROM credentials WHERE kind='session' AND expires_at<=?", (at,))
    token, cid = secret(), uuid4().hex
    if not db.execute("""INSERT INTO credentials
                         SELECT ?,u.id,?,?,d.auth_epoch,u.user_epoch,?,?,?,?,NULL FROM users u,deployment d
                         WHERE u.id=? AND u.status='active'""",
                      (cid, kind, method, label, fingerprint(token), at, expires_at, uid)).rowcount:
        raise AccountError(401, 'invalid_credentials')
    audit(db, uid, 'login_' + method if kind == 'session' else 'issue_' + kind, cid)
    return {'token': token, 'id': cid, 'expires_at': expires_at}


def _principal(db, *, token=None, principal=None):
    by = 'c.digest' if principal is None else 'c.id'
    value = fingerprint(token) if principal is None else principal.credential_id
    row = db.execute(f"""SELECT d.deployment_id,u.id,u.role,c.id,c.kind,d.auth_epoch,u.user_epoch,
                                c.expires_at,c.login_method,u.login,u.display_name
                         FROM credentials c JOIN users u ON u.id=c.user_id CROSS JOIN deployment d
                         WHERE {by}=? AND c.revoked_at IS NULL AND u.status='active'
                           AND c.auth_epoch=d.auth_epoch AND c.user_epoch=u.user_epoch
                           AND (c.login_method!='local' OR (d.mode='single' AND u.id=d.admin_id AND u.role='admin'))""",
                     (value,)).fetchone()
    if not row or row[7] <= now():
        raise AccountError(401, 'invalid_credentials')
    current = Principal(*row)
    if principal is not None and current != principal:
        raise AccountError(401, 'invalid_credentials')
    return current


def _login_record(db, key):
    return db.execute('''SELECT u.id,p.encoded,u.status,u.user_epoch,d.auth_epoch,u.role
                         FROM users u LEFT JOIN passwords p ON p.user_id=u.id CROSS JOIN deployment d
                         WHERE u.login_key=?''', (key,)).fetchone()


class Accounts(AccountStore):
    @classmethod
    def open(cls):
        return cls._open()

    @classmethod
    def initialize(cls, login='admin', password=None):
        """Provision an empty root using STORY_MODE. Never open existing deployments here."""
        _login_key(login, admin=True)
        if password is None and os.getenv('STORY_MODE') == 'multi':
            raise AccountError(400, 'admin_password_required')
        encoded = _new_password(password) if password is not None else None
        with cls._open(exclusive=True, initial=(login, encoded)) as accounts:
            return accounts.deployment_id

    def authenticate(self, token):
        with self._db() as db:
            return _principal(db, token=token)

    def recheck(self, p):
        with self._db() as db:
            _principal(db, principal=p)

    @contextmanager
    def guard(self, p):
        """Hold through publication, never through computation or network waits."""
        with user_locks(self.root, p.user_id):
            self.recheck(p)
            yield p

    @contextmanager
    def _session(self, p, *, write=False, admin=False, target=None):
        ids = (p.user_id,) if target is None else (p.user_id, target)
        with user_locks(self.root, *ids) if write else nullcontext(), self._db(write) as db:
            _principal(db, principal=p)
            if p.kind != 'session' or (admin and p.role != 'admin'):
                raise AccountError(403, 'forbidden')
            yield db

    def local(self, ttl=SESSION_SECONDS):
        """Only after trusted loopback validation, or in the single-mode offline CLI."""
        if self.mode != 'single':
            raise AccountError(403, 'local_login_disabled')
        if type(ttl) is not int or not 0 < ttl <= SESSION_SECONDS:
            raise AccountError(400, 'invalid_session_lifetime')
        with user_locks(self.root, self.admin_id), self._db(write=True) as db:
            if not db.execute("SELECT 1 FROM users WHERE id=? AND role='admin' AND status='active'",
                              (self.admin_id,)).fetchone():
                raise AccountError(401, 'invalid_credentials')
            return _issue(db, self.admin_id, 'local', expires_at=now() + ttl)

    @contextmanager
    def offline(self):
        if any(name in os.environ for name in ('STORY_TOKEN', 'STORY_MANAGE_TOKEN', 'STORY_AUTHOR_TOKEN',
                                               'STORY_ADMIN_TOKEN')):
            raise AccountError(403, 'explicit_credentials_require_service')
        p = self.authenticate(self.local(ttl=300)['token'])
        try:
            yield p
        finally:
            try:
                self.logout(p)
            except AccountError as exc:
                if exc.status != 401:
                    raise

    def login(self, login, password):
        if self.mode != 'multi':
            raise AccountError(403, 'password_login_disabled')
        key = login.lower() if isinstance(login, str) and _LOGIN.fullmatch(login) else None
        with self._db() as db:
            row = _login_record(db, key)
        valid = matches(row and row['encoded'], password)
        with self._db(write=True) as db:
            if valid and row['status'] == 'active' and _login_record(db, key) == row:
                return _issue(db, row['id'], 'password')
            audit(db, None, 'login_password', row and row['id'], 'denied')
        raise AccountError(401, 'invalid_credentials')

    def register(self, login, password, display_name=None):
        if not self.open_signup:
            raise AccountError(403, 'registration_disabled')
        _login_key(login)
        encoded = encode_password(password)
        with self._db(write=True) as db:
            uid = _new_user(db, login, display_name, 'active')
            db.execute('INSERT INTO passwords VALUES (?,?)', (uid, encoded))
            audit(db, uid, 'register', uid)
            return _issue(db, uid, 'password')

    def activate(self, code, password):
        if self.mode != 'multi':
            raise AccountError(403, 'activation_disabled')
        encoded = encode_password(password)
        with self._db(write=True) as db:
            at = now()
            row = db.execute('''UPDATE activations SET consumed_at=? WHERE digest=? AND expires_at>?
                                AND revoked_at IS NULL AND consumed_at IS NULL
                                AND auth_epoch=(SELECT auth_epoch FROM deployment)
                                AND user_epoch=(SELECT user_epoch FROM users WHERE id=activations.user_id
                                                AND status='pending' AND role='user') RETURNING user_id''',
                             (at, fingerprint(code), at)).fetchone()
            if row:
                uid = row[0]
                db.execute('INSERT INTO passwords VALUES (?,?)', (uid, encoded))
                db.execute("UPDATE users SET status='active' WHERE id=?", (uid,))
                audit(db, uid, 'activate', uid)
                return _issue(db, uid, 'password')
            audit(db, None, 'activate', result='denied')
        raise AccountError(400, 'invalid_activation')

    def logout(self, p):
        with self._session(p, write=True) as db:
            db.execute('UPDATE credentials SET revoked_at=? WHERE id=?', (now(), p.credential_id))
            audit(db, p.user_id, 'logout', p.credential_id)

    def verify(self, p, password):
        """Verify the current password. Local source revalidation belongs to the caller."""
        with self._session(p) as db:
            encoded = _password(db, p.user_id)
        if not matches(encoded, password):
            raise AccountError(401, 'invalid_credentials')
        with self._session(p) as db:
            if _password(db, p.user_id) != encoded:
                raise AccountError(401, 'invalid_credentials')

    def change_password(self, p, old_password, new_password):
        self.verify(p, old_password)
        encoded = encode_password(new_password)
        with self._session(p, write=True) as db:
            _replace_password(db, p.user_id, encoded)
            audit(db, p.user_id, 'change_password', p.user_id)

    def issue(self, p, kind, label, expires_at):
        with self._session(p, write=True) as db:
            if kind not in TOKEN_KINDS or not _text(label):
                raise AccountError(400, 'invalid_token_parameters')
            return _issue(db, p.user_id, p.login_method, kind=kind, label=label, expires_at=expires_at)

    def tokens(self, p):
        with self._session(p) as db:
            return [dict(r) for r in db.execute('''SELECT id,kind,label,created_at,expires_at,revoked_at
                        FROM credentials WHERE user_id=? AND kind!='session' ORDER BY rowid''', (p.user_id,))]

    def revoke(self, p, id):
        with self._session(p, write=True) as db:
            if not db.execute("""UPDATE credentials SET revoked_at=? WHERE id=? AND user_id=?
                                 AND kind!='session' AND revoked_at IS NULL""", (now(), id, p.user_id)).rowcount:
                raise AccountError(404, 'token_not_found')
            audit(db, p.user_id, 'revoke', id)

    def users(self, p):
        with self._session(p, admin=True) as db:
            return [dict(r) for r in db.execute('''SELECT id,login,display_name,role,status,created_at
                                                  FROM users ORDER BY rowid''')]

    def invite(self, p, login, display_name=None):
        with self._session(p, admin=True, write=True) as db:
            if self.mode != 'multi':
                raise AccountError(403, 'invitations_disabled')
            uid = _new_user(db, login, display_name, 'pending')
            return _invite(db, p, uid, 'invite')

    def invitation(self, p, id, revoke=False):
        with self._session(p, admin=True, write=True) as db:
            if self.mode != 'multi':
                raise AccountError(403, 'invitations_disabled')
            if _ordinary(db, id) != 'pending':
                raise AccountError(409, 'not_pending')
            db.execute('''UPDATE activations SET revoked_at=? WHERE user_id=?
                          AND consumed_at IS NULL AND revoked_at IS NULL''', (now(), id))
            if revoke:
                audit(db, p.user_id, 'cancel_invitation', id)
                return {'id': id, 'revoked': True}
            return _invite(db, p, id, 'reissue_invitation')

    def set_status(self, p, id, status):
        # Do not create lock files for arbitrary caller-supplied targets.
        with self._session(p, admin=True) as db:
            _ordinary(db, id)
        with self._session(p, admin=True, write=True, target=id) as db:
            previous = _ordinary(db, id)
            if status not in ('active', 'disabled'):
                raise AccountError(400, 'invalid_status')
            if previous == 'pending' or previous == status:
                raise AccountError(409, 'invalid_status_transition')
            db.execute('UPDATE users SET status=? WHERE id=?', (status, id))
            _invalidate(db, id)
            audit(db, p.user_id, 'status_' + status, id)

    def preferences(self, p):
        with self._session(p) as db:
            row = db.execute('SELECT version,data FROM preferences WHERE user_id=?', (p.user_id,)).fetchone()
            return {'version': row[0], 'data': json.loads(row[1])} if row else {'version': 0, 'data': {}}

    def update_preferences(self, p, version, data):
        if type(version) is not int or not 0 <= version < 2**63 - 1:
            raise AccountError(400, 'invalid_version')
        with self._session(p, write=True) as db:
            encoded = _preferences(self, p, data)
            if version == 0:
                changed = db.execute('INSERT INTO preferences VALUES (?,1,?) ON CONFLICT(user_id) DO NOTHING',
                                     (p.user_id, encoded))
            else:
                changed = db.execute('UPDATE preferences SET version=version+1,data=? WHERE user_id=? AND version=?',
                                     (encoded, p.user_id, version))
            if not changed.rowcount:
                raise AccountError(409, 'preferences_changed')
            return {'version': version + 1, 'data': json.loads(encoded)}

    def confirm(self, p, operation, save_id, branch, version, request_id, digest):
        with self._session(p, write=True) as db:
            binding = (operation, save_id, branch, version, request_id, digest)
            if not all(_text(item, 512) for item in binding):
                raise AccountError(400, 'invalid_confirmation_binding')
            code = secret()
            db.execute('INSERT INTO confirmations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (fingerprint(code), p.deployment_id, p.user_id, p.credential_id, p.auth_epoch,
                        p.user_epoch, *binding, min(p.expires_at, now() + 300)))
            audit(db, p.user_id, 'confirm', p.credential_id)
            return code

    def check_confirmation(self, p, confirmation, operation, save_id, branch, version, request_id, digest):
        """Consumption is the successful save receipt, never an account-side precommit."""
        with self._session(p) as db:
            row = db.execute('''SELECT deployment_id,user_id,session_id,auth_epoch,user_epoch,operation,
                                       save_id,branch,version,request_id,request_digest
                                FROM confirmations WHERE digest=? AND expires_at>?''',
                             (fingerprint(confirmation), now())).fetchone()
            if not row or tuple(row) != (p.deployment_id, p.user_id, p.credential_id, p.auth_epoch, p.user_epoch,
                                         operation, save_id, branch, version, request_id, digest):
                raise AccountError(403, 'confirmation_required' if not confirmation else 'invalid_confirmation')


def _ordinary(db, uid):
    row = db.execute('SELECT role,status FROM users WHERE id=?', (uid,)).fetchone()
    if not row:
        raise AccountError(404, 'user_not_found')
    if row['role'] != 'user':
        raise AccountError(403, 'protected_account')
    return row['status']


def _invite(db, p, uid, event):
    code, expires = secret(), now() + 86400
    db.execute('''INSERT INTO activations SELECT id,?,?,user_epoch,?,NULL,NULL FROM users WHERE id=?''',
               (fingerprint(code), p.auth_epoch, expires, uid))
    audit(db, p.user_id, event, uid)
    return {'id': uid, 'code': code, 'expires_at': expires}


def _preferences(accounts, p, data):
    # No free-form provider settings, credentials or grants in the preference store.
    allowed = {'theme', 'language', 'locale', 'font_size', 'font_family', 'line_height', 'compact',
               'reduce_motion', 'notifications', 'model_id'}
    if (not isinstance(data, dict) or data.keys() - allowed or any(
            v is not None and type(v) not in (int, float, bool) and not _text(v) for v in data.values())):
        raise AccountError(400, 'invalid_preferences')
    model = data.get('model_id')
    if model is not None:
        # Offline installs do not load the HTTP/model stack and have no active grants.
        model_budget = sys.modules.get('story_server.model_budget')
        if model_budget is None:
            raise AccountError(403, 'model_not_granted')
        with model_budget._lock:
            budget = model_budget._registry.get((accounts.deployment_id, accounts.root))
            grant = budget.models.get(model) if budget and isinstance(model, str) else None
            if not grant or p.user_id not in grant.assistant:
                raise AccountError(403, 'model_not_granted')
    try:
        return json.dumps(data, allow_nan=False)
    except ValueError:
        raise AccountError(400, 'invalid_preferences') from None


def _new_password(password):
    encoded = encode_password(password)
    if not matches(encoded, password):
        raise AccountError(503, 'password_verification_failed')
    return encoded


def _prompt(new):
    import warnings
    from getpass import GetPassWarning, getpass

    with warnings.catch_warnings():
        warnings.simplefilter('error', GetPassWarning)
        try:
            password = getpass('New administrator password: ' if new else 'Current administrator password: ')
            if new and getpass('Repeat new password: ') != password:
                raise AccountError(400, 'password_mismatch')
            return password
        except (GetPassWarning, EOFError, KeyboardInterrupt, OSError):
            raise AccountError(400, 'secure_password_prompt_required') from None


def _manage(command, target=None, public_reviewed=False):
    with Accounts._open(exclusive=True) as accounts:
        admin = accounts.admin_id
        with accounts._db() as db:
            current = _password(db, admin)
            count = db.execute('SELECT count(*) FROM users').fetchone()[0]
        if command in ('set-password', 'recover-admin'):
            if (command == 'set-password') != (current is None):
                raise AccountError(409, 'use_recover_admin' if current else 'use_set_password')
            encoded = _new_password(_prompt(new=True))
            with accounts._db(write=True) as db:
                _replace_password(db, admin, encoded)
                audit(db, None, command, admin)
            return
        if command != 'switch-mode' or target not in ('multi', 'single') or target == accounts.mode:
            raise AccountError(409, 'invalid_mode_transition')
        if target == 'single' and count != 1:
            raise AccountError(409, 'other_accounts_exist')
        encoded = None
        if target == 'multi':
            if not public_reviewed:
                raise AccountError(400, 'Review public content first, then pass --public-reviewed')
            if current is None:
                encoded = _new_password(_prompt(new=True))
            elif not matches(current, _prompt(new=False)):
                with accounts._db(write=True) as db:
                    audit(db, None, 'switch_mode', admin, 'denied')
                raise AccountError(401, 'invalid_credentials')
        with accounts._switch_transaction() as db:
            if encoded:
                _replace_password(db, admin, encoded)
                audit(db, None, 'set-password', admin)
            db.execute('UPDATE deployment SET mode=?,auth_epoch=auth_epoch+1', (target,))
            db.execute('UPDATE credentials SET revoked_at=? WHERE revoked_at IS NULL', (now(),))
            audit(db, None, 'switch_to_' + target, admin)


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description='Offline Story administration. Stop all services first. '
                                     'Use STORY_DATA_DIR and the current STORY_MODE (default: single).')
    commands = parser.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init', help='Initialize an empty root; multi prompts for a password')
    init.add_argument('--login', default='admin', help='Original administrator login')
    commands.add_parser('set-password', help='First password for the original administrator only')
    commands.add_parser('recover-admin', help='Reset the original administrator password and revoke credentials')
    switch = commands.add_parser('switch-mode', help='Change persisted mode, then update STORY_MODE before restart')
    switch.add_argument('target', choices=('single', 'multi'))
    switch.add_argument('--public-reviewed', action='store_true', help='Acknowledge public content review for multi')
    args = parser.parse_args(argv)
    try:
        if args.command == 'init':
            Accounts.initialize(args.login, _prompt(new=True) if os.getenv('STORY_MODE') == 'multi' else None)
        else:
            _manage(**vars(args))
    except AccountError as exc:
        parser.error(exc.detail)
    if args.command == 'switch-mode':
        print('Restart with STORY_MODE=' + args.target)


if __name__ == '__main__':
    main()
