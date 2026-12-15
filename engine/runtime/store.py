"""Private program data in a timeline frame's ordinary CAS map.

Use bind around a single native start/play/append, then create/publish inside
the same block. Outside bind a scope-only publication is itself one step.
Only native node ids are positions; domain digests are for comparison only.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
import sqlite3

import blocks
import cas
from compiler import canonical
import timeline

from .runtime import Conflict


PREFIX = 'scope/program/'
CONTENT = PREFIX + 'content/'
EXEC = PREFIX + 'exec'
META = PREFIX + 'meta'
ARTIFACT = PREFIX + 'artifact'
TURN_POLICY = 'native_turn_v1'
_publication = ContextVar('scope_publication', default=None)


def turn_policy(view):
    """A pinned native binding survives export, host removal and branch changes."""
    meta = view.get(META)
    if meta is None:
        return None
    bindings = meta.get('bindings', {})
    if TURN_POLICY not in bindings:
        return None
    return _name(bindings[TURN_POLICY])


def require_publication(db, branch, head, view):
    if turn_policy(view) is not None and _publication.get() != (db, branch, head):
        raise ValueError('本档需要确认行动并通过正式回合执行入口发布。')


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _name(value):
    _check(type(value) is str and value, 'expected a nonempty identifier')
    return value


def _object(data):
    _check(type(data) is dict, 'expected JSON object')
    return json.loads(canonical.canonical_bytes(data))


def _generations(meta):
    result = {}
    if type(meta.get('scopes')) is list:
        for scope in meta['scopes']:
            if type(scope) is dict and 'id' in scope and 'gen' in scope:
                key = _name(scope['id'])
                gen = scope['gen']
                _check(key not in result and type(gen) is int and gen > 0, 'invalid generation')
                result[key] = gen
    return result


def _update(pool, root, state, execution, meta, changed, artifact=None):
    # Keep actual records reachable by cas.Store.copy_to, not references to
    # secondary trees hidden in JSON. A dirty scope replaces just its own KV.
    _check(type(state) is dict, 'expected scope map')
    edits = {EXEC: _object(execution), META: _object(meta)}
    if artifact is not None:
        edits[ARTIFACT] = _name(artifact)
    else:
        _name(pool.get(root, ARTIFACT))
    generations = _generations(meta)
    if changed is None:
        dirty = state.keys() | {k[len(CONTENT):] for k, _ in pool.items(root, CONTENT)}
    else:
        _check(not isinstance(changed, (str, bytes)), 'expected scope identifiers')
        dirty = set(changed)
    for sid in dirty:
        key = CONTENT + _name(sid)
        if sid in state:
            edits[key] = [generations.get(sid), _object(state[sid])]
        else:
            _check(pool.get(root, key) is not None, 'unknown removed scope')
            edits[key] = None
    return pool.update(root, edits)


def _read(pool, root):
    artifact = _name(pool.get(root, ARTIFACT))
    meta, execution = pool.get(root, META), pool.get(root, EXEC)
    _check(type(meta) is dict and type(execution) is dict, 'invalid scope program')
    generations = _generations(meta)
    state, roots, manifest = {}, {}, {}
    for key, record in pool.items(root, CONTENT):
        sid = _name(key[len(CONTENT):])
        _check(type(record) is list and len(record) == 2 and type(record[1]) is dict, 'invalid scope record')
        gen, state[sid] = record
        _check(gen == generations.get(sid) and (gen is None or type(gen) is int), 'scope generation mismatch')
        roots[sid] = timeline._digest(['content', state[sid]])
        manifest[sid] = [gen, roots[sid]]
    return dict(artifact=artifact, state=state, execution=execution, meta=meta, scope_roots=roots,
                scope_map_root=timeline._digest(['scopes', manifest]),
                execution_root=timeline._digest(['exec', execution]), meta_root=timeline._digest(['meta', meta]))


@dataclass
class _Binding:
    branch: str
    parent: int | None
    revision: int | None
    next_id: int
    published_root: str | None = None


class TimelineStore:
    """One caller-owned SQLite connection. Never share it across concurrent operations."""

    def __init__(self, db: sqlite3.Connection):
        self._db = db
        self._cache = self._binding = None
        if not self._initialized():
            with self._transaction(write=True):
                if not self._initialized():
                    _check(not db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone()
                           and db.execute('PRAGMA user_version').fetchone()[0] == 0, 'expected empty database')
                    timeline.schema(db)
        _check(db.execute('PRAGMA user_version').fetchone()[0] == timeline.DB_VERSION, 'unsupported timeline')
        identity, = db.execute('SELECT id FROM save_identity')
        self._save_id = _name(identity[0])

    def _initialized(self):
        return self._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nodes'").fetchone()

    @property
    def save_id(self):
        return self._save_id

    @contextmanager
    def _transaction(self, *, write=False):
        db = self._db
        nested = db.in_transaction
        cache, self._cache = self._cache, None
        db.execute('SAVEPOINT program_op' if nested else 'BEGIN IMMEDIATE' if write else 'BEGIN')
        try:
            version = db.execute('PRAGMA data_version').fetchone()[0]
            if not nested and cache and cache[:2] == (version, db.total_changes):
                pool = cache[2]
            else:
                pool = cas.Store(db)
            yield pool
            db.execute('RELEASE program_op' if nested else 'COMMIT')
            if not nested:
                self._cache = version, db.total_changes, pool
        except BaseException as exc:
            if db.in_transaction:
                if nested:
                    db.execute('ROLLBACK TO program_op')
                    db.execute('RELEASE program_op')
                else:
                    db.execute('ROLLBACK')
            if getattr(exc, 'sqlite_errorcode', None) == sqlite3.SQLITE_BUSY_SNAPSHOT:
                raise Conflict('stale transaction snapshot') from exc
            raise

    def _position(self, branch):
        _, node, (identity, revision) = timeline.position(self._db, _name(branch))
        if identity != self.save_id:
            raise Conflict('save identity changed')
        _check(type(revision) is int and revision >= 0, 'invalid branch revision')
        return node, revision

    def _baseline(self, branch, expected):
        node, revision = self._position(branch)
        if type(expected) is not int or revision != expected:
            raise Conflict('stale revision')
        return node

    @contextmanager
    def bind(self, branch='main', *, expected_revision=None):
        """Bind one publication to a fresh native node. None means start.

        prepare() runs before entering. Inside the block, call timeline.play
        or append, then publish(store, branch, expected_revision). The prepared
        callback still sees its baseline until it publishes. Missing, duplicate
        or stale publications roll back the entire operation.
        """
        if self._binding:
            raise Conflict('nested scope binding')
        with self._transaction(write=True):
            next_id = self._db.execute('SELECT coalesce(max(id),-1)+1 FROM nodes').fetchone()[0]
            if expected_revision is None:
                if branch != 'main' or next_id:
                    raise Conflict('expected fresh timeline')
                parent = None
            else:
                parent = self._baseline(branch, expected_revision)
            binding = self._binding = _Binding(branch, parent, expected_revision, next_id)
            token = _publication.set((self._db, branch, parent))
            try:
                yield self
                if binding.published_root is None:
                    raise Conflict('missing scope publication')
                if timeline.reader(self._db, self._target(binding)).root != binding.published_root:
                    raise Conflict('scope publication was rolled back or replaced')
            finally:
                _publication.reset(token)
                self._binding = None

    def _target(self, binding):
        revision = 0 if binding.parent is None else binding.revision + 1
        node = self._baseline(binding.branch, revision)
        if node != binding.next_id or (node and timeline.parent(self._db, node) != binding.parent):
            raise Conflict('expected one new native node')
        return node

    def _snapshot(self, pool, branch, node, revision):
        view = timeline.reader(self._db, node)
        parent = timeline.parent(self._db, node) if node else None
        # Like timeline.context_scope: ordinary appends advance both counters.
        # Fork/export changes the namespace, undo changes the offset (even ABA).
        epoch = [self.save_id, branch, revision - view.hot['step']]
        delivery = -1 if revision < 0 else int(timeline._digest(epoch), 16)
        return dict(branch=branch, head=node, parent=parent, revision=revision,
                    delivery_revision=delivery, **_read(pool, view.root))

    def _write(self, pool, branch, expected, state, execution, meta, changed, *, artifact=None):
        db = self._db
        binding = self._binding
        if binding:
            if (binding.published_root is not None or binding.branch != branch or expected != binding.revision
                    or (artifact is not None) != (binding.parent is None)):
                raise Conflict('stale or foreign publication')
            node = self._target(binding)
        else:
            node = self._baseline(branch, expected)
        view = timeline.reader(db, node)
        root = _update(pool, view.root, state, execution, meta, changed, artifact)
        frame = {**view.hot, blocks.ROOT: root}
        if binding:
            timeline._promote(db, node, frame)
        else:
            # Standalone commits and late replies change no game facts or clocks.
            frame['step'] += 1
            if not frame['turn']['narration']:
                # Only the opening node permits an empty body.
                frame['turn'] = dict(frame['turn'], narration='状态已更新。')
            node = timeline._append(db, node, view.hot, frame, True, branch)
        snapshot = self._snapshot(pool, branch, node, self._position(branch)[1])
        if binding:
            binding.published_root = root
        return snapshot

    def create(self, branch, artifact, state, execution, meta):
        _name(artifact)
        with self._transaction(write=True) as pool:
            if self._binding:
                return self._write(pool, branch, None, state, execution, meta, None, artifact=artifact)
            if not self._db.execute('SELECT 1 FROM nodes').fetchone():
                from state import initial
                with self.bind():
                    timeline.start(self._db, initial(seed=1))
                    result = self.create('main', artifact, state, execution, meta)
                if branch == 'main':
                    return result
                return self.fork('main', branch, 0)
            self._fork(branch, 0, False)
            return self._write(pool, branch, 0, state, execution, meta, None, artifact=artifact)

    def publish(self, branch, expected_revision, state, execution, meta, *, changed=None):
        """None replaces all scopes. Otherwise only named scopes are read; omission deletes."""
        if type(expected_revision) is not int:
            raise Conflict('stale revision')
        with self._transaction(write=True) as pool:
            return self._write(pool, branch, expected_revision, state, execution, meta, changed)

    def _ancestor(self, tip, node):
        _check(type(node) is int and node >= 0, 'invalid node')
        return self._db.execute(timeline.ANCESTORS + 'SELECT 1 FROM path WHERE id=?', (tip, node)).fetchone()

    @staticmethod
    def _archive(branch, node):
        return 'scope-' + timeline._digest([branch, node])[:40]

    def load(self, branch, *, head=None):
        """Archived snapshots are read-only, with no live revision or delivery token."""
        with self._transaction() as pool:
            binding = self._binding
            if (binding and binding.branch == branch and binding.parent is not None
                    and binding.published_root is None):
                node, revision = binding.parent, binding.revision
            else:
                node, revision = self._position(branch)
            if head is not None:
                _check(type(head) is int, 'invalid node')
                if head != node:
                    if not self._ancestor(node, head):
                        tags = self._db.execute("SELECT name,node FROM tags WHERE name LIKE 'scope-%'")
                        _check(any(name == self._archive(branch, tip) and self._ancestor(tip, head)
                                   for name, tip in tags), 'not in branch history')
                    node, revision = head, -1
            return self._snapshot(pool, branch, node, revision)

    def _fork(self, name, node, activate):
        if self._binding or self._db.execute('SELECT 1 FROM branches WHERE name=?', (_name(name),)).fetchone():
            raise Conflict('branch already exists or binding active')
        timeline.mark(self._db, name, node, branch=True, activate=activate)

    def fork(self, branch, new_branch, expected_revision, *, activate=False):
        with self._transaction(write=True) as pool:
            node = self._baseline(branch, expected_revision)
            self._fork(new_branch, node, activate)
            return self._snapshot(pool, new_branch, node, 0)

    def rewind(self, branch, head, expected_revision):
        with self._transaction(write=True) as pool:
            if self._binding:
                raise Conflict('binding active')
            node = self._baseline(branch, expected_revision)
            _check(self._ancestor(node, head), 'not an ancestor')
            if node != head:
                timeline.mark(self._db, self._archive(branch, node), node, branch=False)
            timeline.move(self._db, head, branch=branch)
            return self._snapshot(pool, branch, head, self._position(branch)[1])

    def history(self, branch):
        """Native lineage, newest node first. No scope content reads."""
        with self._transaction():
            node, _ = self._position(branch)
            rows = self._db.execute(timeline.ANCESTORS + 'SELECT id FROM path', (node,))
            result = [row[0] for row in rows]
            _check(result and result[-1] == 0, 'missing parent')
            return result
