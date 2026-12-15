"""Trusted v8 timeline. One caller-owned SQLite connection, no runtime callbacks.

Only the branch references are mutable. Delivery epochs belong to references,
not commits: restoring a queue never restores the authority to answer it.
"""

from contextlib import contextmanager
import json
import sqlite3
from typing import NamedTuple
import uuid

import cas
from compiler_v8 import canonical


class Conflict(ValueError):
    """The branch was already created or the expected revision is stale."""


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _name(value):
    _check(type(value) is str and value, 'expected a nonempty identifier')
    return value


class _Pool:
    """Route only cas.py's fixed SQL to our private object pool."""

    def __init__(self, db):
        self.db = db

    def execute(self, sql, args=()):
        _check('cas_objects' in sql, 'unexpected CAS statement')
        return self.db.execute(sql.replace('cas_objects', 'v8_cas_objects'), args)


class _Commit(NamedTuple):
    parent: str | None
    artifact: str
    scope_map_root: str
    execution_root: str
    meta_root: str

    @property
    def cid(self):
        return canonical.digest(['v8/commit', *self])


class _Ref(NamedTuple):
    branch: str
    head: str
    revision: int
    delivery_revision: int

    def checksum(self, save_id):
        return canonical.digest(['v8/ref', save_id, *self])


def _write_tree(pool, kind, data, root=''):
    # The marker separates domains, including empty trees. Box JSON null so
    # that CAS's None edit remains available for actual field removal.
    _check(type(data) is dict, 'expected JSON object')
    ordered = json.loads(canonical.canonical_bytes(data))
    edits = {'': kind, **{':' + k: [v] for k, v in ordered.items()}}
    for key, _ in pool.items(root):
        if key not in edits:
            edits[key] = None
    return pool.update(root, edits)


def _read_tree(pool, kind, root):
    items = pool.items(root)
    _check(next(items, None) == ('', kind), 'wrong CAS root kind')
    data = {}
    for key, box in items:
        _check(key.startswith(':') and type(box) is list and len(box) == 1, 'invalid CAS field')
        data[key[1:]] = box[0]
    return data


def _generations(meta):
    # A verified topology supplies generations. Hosts with opaque metadata
    # may instead pin the entire binding via the immutable artifact digest.
    scopes = meta.get('scopes')
    if type(scopes) is not list:
        return {}
    result = {}
    for s in scopes:
        if type(s) is dict and 'id' in s and 'gen' in s:
            key = _name(s['id'])
            _check(key not in result and type(s['gen']) is int and s['gen'] > 0, 'invalid generation')
            result[key] = s['gen']
    return result


def _write_map(pool, root, state, changed, generations):
    _check(type(state) is dict, 'expected scope map')
    if changed is None:
        dirty = state.keys() | {key for key, _ in pool.items(root)}
    else:
        _check(not isinstance(changed, (str, bytes)), 'expected scope identifiers')
        dirty = set(changed)
    edits = {}
    for key in dirty:
        old = pool.get(root, _name(key))
        if key not in state:
            _check(old is not None, 'unknown removed scope')
            edits[key] = None
        else:
            content = _write_tree(pool, 'scope', state[key], old[1] if old else '')
            edits[key] = [generations.get(key), content]
    return pool.update(root, edits)


class TimelineStore:
    """Operations commit on their own or nest in an existing transaction.

    Serialize use of one connection; independent writers use separate connections.
    Like the engine's CAS, only verified bytes (never mutable values) are cached.
    """

    def __init__(self, db: sqlite3.Connection):
        self._db = db
        self._cache = None
        if not self._initialized():
            with self._transaction(write=True):
                if not self._initialized():
                    self._schema()
        self._save_id = self._identity()

    def _initialized(self):
        return self._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v8_identity'").fetchone()

    def _schema(self):
        db = self._db
        db.execute('CREATE TABLE v8_identity (singleton INTEGER PRIMARY KEY CHECK(singleton=1), id TEXT NOT NULL)')
        db.execute('INSERT INTO v8_identity VALUES (1,?)', (uuid.uuid4().hex,))
        cas.schema(_Pool(db))
        db.execute('''CREATE TABLE v8_commits (
            cid TEXT PRIMARY KEY, parent TEXT REFERENCES v8_commits(cid), artifact TEXT NOT NULL,
            scope_map_root TEXT NOT NULL, execution_root TEXT NOT NULL, meta_root TEXT NOT NULL
        ) WITHOUT ROWID''')
        db.execute('''CREATE TABLE v8_branches (
            branch TEXT PRIMARY KEY, head TEXT NOT NULL REFERENCES v8_commits(cid),
            revision INTEGER NOT NULL, delivery_revision INTEGER NOT NULL UNIQUE, checksum TEXT NOT NULL
        ) WITHOUT ROWID''')
        db.execute('''CREATE TABLE v8_retained (
            branch TEXT REFERENCES v8_branches(branch), head TEXT REFERENCES v8_commits(cid),
            PRIMARY KEY(branch,head)
        ) WITHOUT ROWID''')

    def _identity(self):
        row = self._db.execute('SELECT id FROM v8_identity WHERE singleton=1').fetchone()
        _check(row and type(row[0]) is str and uuid.UUID(row[0]).hex == row[0], 'invalid save identity')
        return row[0]

    @property
    def save_id(self) -> str:
        return self._save_id

    @contextmanager
    def _transaction(self, *, write=False):
        db = self._db
        nested = db.in_transaction
        cache, self._cache = self._cache, None
        db.execute('SAVEPOINT v8_op' if nested else 'BEGIN IMMEDIATE' if write else 'BEGIN')
        try:
            # total_changes catches same-connection edits, data_version other
            # connections. Never carry cached objects out of a caller transaction.
            version = db.execute('PRAGMA data_version').fetchone()[0]
            if not nested and cache and cache[:2] == (version, db.total_changes):
                pool = cache[2]
            else:
                pool = cas.Store(_Pool(db))
            yield pool
            db.execute('RELEASE v8_op' if nested else 'COMMIT')
            if not nested:
                self._cache = version, db.total_changes, pool
        except BaseException as exc:
            if db.in_transaction:
                if nested:
                    db.execute('ROLLBACK TO v8_op')
                    db.execute('RELEASE v8_op')
                else:
                    db.execute('ROLLBACK')
            if getattr(exc, 'sqlite_errorcode', None) == sqlite3.SQLITE_BUSY_SNAPSHOT:
                raise Conflict('stale transaction snapshot') from exc
            raise

    def _ref(self, branch):
        row = self._db.execute('''SELECT head,revision,delivery_revision,checksum FROM v8_branches
                                  WHERE branch=?''', (_name(branch),)).fetchone()
        _check(row, 'unknown branch')
        ref = _Ref(branch, *row[:3])
        _check(self._identity() == self.save_id and row[3] == ref.checksum(self.save_id),
               'branch checksum mismatch')
        return ref

    def _baseline(self, branch, expected):
        ref = self._ref(branch)
        if type(expected) is not int or ref.revision != expected:
            raise Conflict('stale revision')
        return ref

    def _commit(self, head):
        row = self._db.execute('''SELECT c.parent,c.artifact,c.scope_map_root,c.execution_root,c.meta_root,
                                         p.artifact FROM v8_commits c LEFT JOIN v8_commits p ON p.cid=c.parent
                                  WHERE c.cid=?''', (head,)).fetchone()
        _check(row, 'missing timeline commit')
        commit = _Commit(*row[:5])
        _check(commit.cid == head, 'commit checksum mismatch')
        _check(commit.parent is None or row[5] == commit.artifact, 'missing or incompatible parent')
        return commit

    def _chain(self, head):
        while head is not None:
            commit = self._commit(head)
            yield head
            head = commit.parent

    def _snapshot(self, pool, ref):
        commit = self._commit(ref.head)
        meta = _read_tree(pool, 'meta', commit.meta_root)
        execution = _read_tree(pool, 'execution', commit.execution_root)
        generations = _generations(meta)
        roots = {}
        for key, (gen, cid) in pool.items(commit.scope_map_root):
            _check(gen == generations.get(key), 'scope generation mismatch')
            roots[key] = cid
        state = {key: _read_tree(pool, 'scope', cid) for key, cid in roots.items()}
        return dict(**ref._asdict(), **commit._asdict(), scope_roots=roots,
                    state=state, execution=execution, meta=meta)

    def _append(self, pool, state, execution, meta, *, artifact=None, parent=None, changed=None):
        base = self._commit(parent) if parent else None
        topology = _write_tree(pool, 'meta', meta, base.meta_root if base else '')
        queue = _write_tree(pool, 'execution', execution, base.execution_root if base else '')
        scopes = _write_map(pool, base.scope_map_root if base else '', state, changed, _generations(meta))
        commit = _Commit(parent, base.artifact if base else _name(artifact), scopes, queue, topology)
        cid = commit.cid
        self._db.execute('INSERT INTO v8_commits VALUES (?,?,?,?,?,?) ON CONFLICT(cid) DO NOTHING',
                         (cid, *commit))
        return cid

    def _epoch(self):
        return self._db.execute('SELECT coalesce(max(delivery_revision),-1)+1 FROM v8_branches').fetchone()[0]

    def _new(self, pool, branch, head):
        ref = _Ref(_name(branch), head, 0, self._epoch())
        result = self._db.execute('INSERT INTO v8_branches VALUES (?,?,?,?,?) ON CONFLICT(branch) DO NOTHING',
                                  (*ref, ref.checksum(self.save_id)))
        if result.rowcount != 1:
            raise Conflict('branch already exists')
        return self._snapshot(pool, ref)

    def _move(self, pool, old, head, epoch):
        ref = _Ref(old.branch, head, old.revision + 1, epoch)
        result = self._db.execute('''UPDATE v8_branches SET head=?,revision=?,delivery_revision=?,checksum=?
                                     WHERE branch=? AND head=? AND revision=? AND delivery_revision=?''',
                                  (*ref[1:], ref.checksum(self.save_id), *old))
        if result.rowcount != 1:
            raise Conflict('branch moved')
        return self._snapshot(pool, ref)

    def create(self, branch: str, artifact: str, state: dict, execution: dict, meta: dict) -> dict:
        with self._transaction(write=True) as pool:
            _check(self._identity() == self.save_id, 'save identity changed')
            head = self._append(pool, state, execution, meta, artifact=artifact)
            return self._new(pool, branch, head)

    def load(self, branch: str, *, head=None) -> dict:
        """Archived snapshots are read-only, with no live revision or delivery token."""
        with self._transaction() as pool:
            ref = self._ref(branch)
            if head is not None and head != ref.head:
                _name(head)
                if head not in self._chain(ref.head):
                    tips = self._db.execute('SELECT head FROM v8_retained WHERE branch=?', (branch,))
                    _check(any(head in self._chain(tip) for tip, in tips), 'not in branch history')
                ref = _Ref(branch, head, -1, -1)
            return self._snapshot(pool, ref)

    def publish(self, branch: str, expected_revision: int, state: dict, execution: dict,
                meta: dict, *, changed=None) -> dict:
        """None replaces all scopes. Otherwise only named scopes are read; omission deletes."""
        with self._transaction(write=True) as pool:
            ref = self._baseline(branch, expected_revision)
            head = self._append(pool, state, execution, meta, parent=ref.head, changed=changed)
            return self._move(pool, ref, head, ref.delivery_revision)

    def fork(self, branch: str, new_branch: str, expected_revision: int) -> dict:
        with self._transaction(write=True) as pool:
            ref = self._baseline(branch, expected_revision)
            return self._new(pool, new_branch, ref.head)

    def rewind(self, branch: str, head: str, expected_revision: int) -> dict:
        with self._transaction(write=True) as pool:
            ref = self._baseline(branch, expected_revision)
            _check(_name(head) in self._chain(ref.head), 'not an ancestor')
            if head != ref.head:
                self._db.execute('INSERT INTO v8_retained VALUES (?,?) ON CONFLICT DO NOTHING', (branch, ref.head))
            return self._move(pool, ref, head, self._epoch())

    def history(self, branch: str) -> list:
        """Current lineage, newest CID first. No scope content reads."""
        with self._transaction():
            return list(self._chain(self._ref(branch).head))
