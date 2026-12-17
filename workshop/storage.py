"""Standalone index or a request's private, offline Workshop index."""

from collections.abc import Callable
from contextlib import AbstractContextManager, closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import stat
from uuid import uuid4


@dataclass(frozen=True)
class PersonalScope:
    """Authenticated identity and storage guards supplied by the embedding host."""
    root: Path
    deployment_id: str
    user_id: str
    kind: str
    epoch: int
    reserve: Callable[[int], AbstractContextManager]
    publication: Callable[[], AbstractContextManager]
    features: frozenset[str] = frozenset()


_personal = ContextVar[PersonalScope | None]('workshop_personal', default=None)
scope = _personal.get


@contextmanager
def personal(user: PersonalScope):
    if ('workshop' not in user.features or user.kind not in ('session', 'manage')
            or not user.deployment_id or not user.user_id):
        raise PermissionError('个人工坊未开放')
    token = _personal.set(user)
    try:
        yield user
    finally:
        _personal.reset(token)


def standalone():
    if scope() is not None:
        raise PermissionError('个人工坊不允许此操作')


def plan_scope(user):
    return json.dumps([user.deployment_id, user.user_id, user.epoch])


def _path(user):
    home = user.root / 'workshop'
    for directory in (user.root, home):
        if directory.is_symlink() or getattr(directory, 'is_junction', lambda: False)():
            raise PermissionError('工坊目录不安全')
    path = home / 'index.sqlite'
    for suffix in ('', '-journal', '-wal', '-shm'):
        try:
            info = path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError('工坊索引不安全')
    return path


_PRIVATE = '''
    CREATE TABLE owner (deployment TEXT, user TEXT);
    ALTER TABLE plans ADD COLUMN owner TEXT NOT NULL;
'''


def _initialize(db, user, schema):
    with db:
        db.executescript('PRAGMA auto_vacuum=FULL; BEGIN IMMEDIATE;' + schema + _PRIVATE)
        db.execute('INSERT INTO owner VALUES (?,?)', (user.deployment_id, user.user_id))


@contextmanager
def _private(user, schema, readonly):
    path = _path(user)
    if not path.exists():
        if readonly:
            with closing(sqlite3.connect(':memory:', isolation_level=None)) as db:
                _initialize(db, user, schema)
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA query_only=ON')
                yield db
            return
        with user.reserve(256 * 1024), user.publication():
            path = _path(user)
            if not path.exists():
                path.parent.mkdir(mode=0o700, exist_ok=True)
                staged = path.with_name(f'.{uuid4().hex}.sqlite')
                staged.touch(mode=0o600, exist_ok=False)
                try:
                    with closing(sqlite3.connect(staged, isolation_level=None)) as db:
                        _initialize(db, user, schema)
                    # The per-user publication guard serializes all creators.
                    staged.replace(path)
                finally:
                    staged.unlink(missing_ok=True)
    uri = path.absolute().as_uri() + ('?mode=ro' if readonly else '?mode=rw')
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA temp_store=MEMORY')
        if db.execute('SELECT * FROM owner').fetchall() != [(user.deployment_id, user.user_id)]:
            raise PermissionError('工坊索引归属不符')
        db.row_factory = sqlite3.Row
        yield db


@contextmanager
def writing(db, size):
    """Reserve growth and rollback journal before taking auth, then SQLite locks."""
    user = scope()
    if user is None:
        with db:
            db.execute('BEGIN IMMEDIATE')
            yield
        return
    page = db.execute('PRAGMA page_size').fetchone()[0]
    pages = db.execute('PRAGMA page_count').fetchone()[0]
    limit = pages + (size * 2 + 512 * 1024) // page
    with user.reserve((limit - pages) * page + pages * (page + 32)), user.publication(), db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('PRAGMA page_count').fetchone()[0] > pages:
            raise ValueError('工坊索引已变化，请重试')
        db.execute(f'PRAGMA max_page_count={limit}')
        yield


@contextmanager
def index(schema='', *, readonly=False):
    user = scope()
    if user is not None:
        if not schema:
            raise PermissionError('个人工坊不支持资源站')
        with _private(user, schema, readonly) as db:
            yield db
        return
    home = Path(os.getenv('STORY_WORKSHOP_HOME') or Path.home() / '.local/share/meanwhile/workshop')
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(home / 'index.sqlite', timeout=10, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE IF NOT EXISTS registry_sources (name TEXT PRIMARY KEY, url TEXT NOT NULL)')
        db.executescript(schema)
        yield db
    finally:
        db.close()
