"""Private SQLite deployment, lifetime lease, and publication locks."""

import os
import re
import sqlite3
import stat
import threading
import time
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from uuid import uuid4

import local_files
import portalocker

from . import ROOT
from .account_secrets import AccountError

_DB = 'accounts.sqlite'
_MARKER = '.story-deployment'
_LEASE = '.accounts.lock'
_SWITCH = '.switching'
_ID = re.compile('[0-9a-f]{32}')
_held = threading.local()


def now():
    return int(time.time())


def audit(db, actor, event, target=None, result='ok'):
    db.execute('INSERT INTO audit VALUES (?,?,?,?,?)', (now(), actor, event, target, result))


def _private(info, directory=False):
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    permissions = 0o700 if directory else 0o600
    if (local_files.linked(info) or not expected(info.st_mode) or (not directory and info.st_nlink != 1)
            or (os.name != 'nt' and (info.st_uid != os.geteuid() or info.st_mode & 0o777 != permissions))):
        raise AccountError(503, 'unsafe_account_storage')


def _root(create):
    raw = os.getenv('STORY_DATA_DIR', str(Path.home() / '.local' / 'share' / 'meanwhile'))
    if not raw:
        raise AccountError(503, 'invalid_data_directory')
    root = Path(raw).expanduser().absolute()
    if '..' in root.parts or any(root.resolve().is_relative_to(p) for p in (ROOT, (ROOT / 'admin/dist').resolve())):
        raise AccountError(503, 'invalid_data_directory')
    # Reject linked components before creating anything, including a linked parent.
    for path in (*reversed(root.parents), root):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if not create:
                raise AccountError(503, 'deployment_not_initialized') from None
            path.mkdir(mode=0o700, exist_ok=True)
            info = path.lstat()
        if local_files.linked(info) or not stat.S_ISDIR(info.st_mode):
            raise AccountError(503, 'unsafe_data_directory')
        if os.name != 'nt' and (info.st_uid not in (0, os.geteuid())
                                or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
            raise AccountError(503, 'unsafe_data_directory')
    _private(info, directory=True)
    return root


def _file(folder, name, flags):
    stream = os.fdopen(local_files.open_file(folder, name, flags | os.O_RDWR), 'r+b')
    try:
        _private(os.fstat(stream.fileno()))
        return stream
    except BaseException:
        stream.close()
        raise


def _create(folder, name, contents=b''):
    with _file(folder, name, os.O_CREAT | os.O_EXCL) as stream:
        stream.write(contents)
        stream.flush()
        os.fsync(stream.fileno())
    local_files.sync_directory(folder)


@contextmanager
def user_locks(root, *ids):
    """Reenter only on the same thread, even across different Accounts handles."""
    if any(not isinstance(uid, str) or not _ID.fullmatch(uid) for uid in ids):
        raise AccountError(404, 'user_not_found')
    if getattr(_held, 'pid', None) != os.getpid():
        _held.pid, _held.keys = os.getpid(), set()
    with ExitStack() as stack:
        try:
            for uid in sorted(set(ids)):
                key = (root, uid)
                if key in _held.keys:
                    continue
                if any(other == root and ordered > uid for other, ordered in _held.keys):
                    raise AccountError(503, 'authorization_lock_order')
                with local_files.directory(root) as folder:
                    stream = stack.enter_context(_file(folder, f'.auth-{uid}.lock', os.O_CREAT))
                local_files.lock_file(stream)
                _held.keys.add(key)
                stack.callback(_held.keys.remove, key)
        except (OSError, ValueError):
            raise AccountError(503, 'authorization_lock_unavailable') from None
        yield


class AccountStore:
    """Use one handle per service lifetime, or one per offline command."""

    @classmethod
    def _open(cls, *, exclusive=False, initial=None):
        mode = os.getenv('STORY_MODE', 'single')
        signup = os.getenv('STORY_OPEN_SIGNUP', '0')
        if mode not in ('single', 'multi') or signup not in ('0', '1'):
            raise AccountError(503, 'invalid_account_configuration')
        create = initial is not None or (mode == 'single' and not exclusive)
        try:
            root = _root(create)
            with local_files.directory(root) as folder, local_files.locked(folder), ExitStack() as stack:
                root_info = local_files.info(folder)
                _private(root_info, directory=True)
                fresh = not any(root.iterdir())
                if fresh and not create:
                    raise AccountError(503, 'deployment_not_initialized')
                if not fresh and initial is not None:
                    raise AccountError(409, 'data_directory_not_empty')
                if fresh:
                    _create(folder, _LEASE)
                lease = _file(folder, _LEASE, 0)
                stack.callback(lease.close)
                portalocker.lock(lease, portalocker.LOCK_NB | (portalocker.LOCK_EX if exclusive else portalocker.LOCK_SH))
                self = cls()
                self.root, self.mode, self._lease = root, mode, lease
                self._root_info = root_info
                self.open_signup = mode == 'multi' and signup == '1'
                self._path = root / _DB
                if fresh:
                    self._initialize(folder, *(initial or ('admin', None)))
                if os.path.lexists(root / _SWITCH):
                    raise AccountError(503, 'mode_switch_incomplete')
                with _file(folder, _MARKER, 0) as stream:
                    marker = stream.read(100).decode('ascii')
                if not re.fullmatch(r'v1:[0-9a-f]{32}:[0-9a-f]{32}', marker):
                    raise AccountError(503, 'invalid_deployment_marker')
                _, self.deployment_id, self.admin_id = marker.split(':')
                self._validate()
                stack.pop_all()
                return self
        except portalocker.exceptions.LockException:
            raise AccountError(503, 'deployment_in_use') from None
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            raise AccountError(503, 'account_store_unavailable') from None

    def close(self):
        self._lease.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _connect(self):
        if self._lease.closed:
            raise AccountError(503, 'account_store_closed')
        info = self.root.lstat()
        _private(info, directory=True)
        lease = (self.root / _LEASE).lstat()
        _private(lease)
        if (not os.path.samestat(info, self._root_info)
                or not os.path.samestat(lease, os.fstat(self._lease.fileno()))):
            raise AccountError(503, 'deployment_replaced')
        _private(self._path.lstat())
        for suffix in ('-journal', '-wal', '-shm'):
            try:
                _private((self.root / (_DB + suffix)).lstat())
            except FileNotFoundError:
                pass
        db = sqlite3.connect(self._path.as_uri() + '?mode=rw', uri=True, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        return db

    @contextmanager
    def _db(self, write=False):
        try:
            with closing(self._connect()) as db, db:
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                if db.execute('PRAGMA user_version').fetchone()[0] != 1 or not db.execute(
                        'SELECT 1 FROM deployment WHERE singleton=1 AND deployment_id=? AND admin_id=? AND mode=?',
                        (self.deployment_id, self.admin_id, self.mode)).fetchone():
                    raise AccountError(503, 'deployment_mismatch')
                yield db
        except (sqlite3.Error, OSError):
            raise AccountError(503, 'account_store_unavailable') from None

    def _initialize(self, folder, login, encoded):
        if self.mode == 'multi' and not encoded:
            raise AccountError(400, 'admin_password_required')
        _create(folder, _DB)
        deployment, admin = uuid4().hex, uuid4().hex
        with closing(self._connect()) as db, db:
            db.executescript(Path(__file__).with_name('account_schema.sql').read_text(encoding='utf8'))
            db.execute("INSERT INTO users VALUES (?,?,?,?,'admin','active',1,?)",
                       (admin, login, login.lower(), login, now()))
            db.execute('INSERT INTO deployment VALUES (1,?,?,?,1)', (deployment, admin, self.mode))
            if encoded:
                db.execute('INSERT INTO passwords VALUES (?,?)', (admin, encoded))
            audit(db, None, 'initialize_' + self.mode, admin)
        # This is the last write. Any incomplete initialization leaves a nonempty,
        # unmarked root which must never be treated as a fresh deployment.
        _create(folder, _MARKER, f'v1:{deployment}:{admin}'.encode('ascii'))

    def _validate(self):
        with self._db() as db:
            required = {'users', 'passwords', 'credentials', 'confirmations', 'activations', 'preferences', 'audit'}
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if (required - tables or db.execute('PRAGMA quick_check').fetchone()[0] != 'ok'
                    or db.execute('PRAGMA foreign_key_check').fetchone()):
                raise AccountError(503, 'invalid_account_schema')
            admin = db.execute("""SELECT encoded FROM users LEFT JOIN passwords ON users.id=passwords.user_id
                                  WHERE id=? AND role='admin' AND status='active'""", (self.admin_id,)).fetchone()
            if (not admin or (self.mode == 'multi' and not admin[0])
                    or (self.mode == 'single' and db.execute('SELECT count(*) FROM users').fetchone()[0] != 1)):
                raise AccountError(503, 'invalid_administrator')

    @contextmanager
    def _switch_transaction(self):
        try:
            with local_files.directory(self.root) as folder:
                _create(folder, _SWITCH)
                with self._db(write=True) as db:
                    yield db
                local_files.unlink(folder, _SWITCH)
                local_files.sync_directory(folder)
        except OSError:
            raise AccountError(503, 'mode_switch_incomplete') from None
