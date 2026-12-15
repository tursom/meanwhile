"""Opt-in, host-only pairing of native nodes and v8 commits in one SQLite slot.

Use timeline.schema(db) as usual, then NativeTimeline(db).start(...). All changes
to paired branches must go through this adapter. Native readers, exports and
summaries know nothing about the private roots. Never send a Position, replay
result or store to a player/worker; project through the authorized runtime.

Only run()'s prepare phase may consult a model. The trusted create/publish
callbacks do synchronous local work on the supplied store, never commit the
connection or dispatch tasks. Open a fresh runtime per callback and discard it
afterwards: the enclosing transaction can still roll back.
"""

from contextlib import contextmanager
from dataclasses import dataclass

import timeline

from .runtime import Conflict
from .store import TimelineStore


@dataclass(frozen=True)
class Position:
    save_id: str
    branch: str
    node: int
    native_revision: int
    head: str
    revision: int
    delivery_revision: int


@contextmanager
def _transaction(db, *, write=False):
    """Own the transaction or isolate just this operation in the caller's."""
    nested = db.in_transaction
    if nested:
        db.execute('SAVEPOINT v8_native')
    else:
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
    try:
        yield
        db.execute('RELEASE v8_native' if nested else 'COMMIT')
    except BaseException:
        if db.in_transaction:
            if nested:
                db.execute('ROLLBACK TO v8_native')
                db.execute('RELEASE v8_native')
            else:
                db.execute('ROLLBACK')
        raise


class NativeTimeline:
    def __init__(self, db):
        self.db = db
        self.store = TimelineStore(db)

    def _anchor(self, node):
        row = self.db.execute('SELECT head FROM v8_native_nodes WHERE node=?', (node,)).fetchone()
        if not row:
            raise Conflict('native node has no v8 anchor')
        return row[0]

    def _read(self, branch, *, insert=False):
        if not isinstance(branch, str):
            raise ValueError('explicit branch required')
        _, node, (identity, revision) = timeline.position(self.db, branch)
        snapshot = self.store.load(branch)
        head = snapshot['head']
        if insert:
            self.db.execute('INSERT INTO v8_native_nodes(node,head) VALUES (?,?)', (node, head))
        elif self._anchor(node) != head:
            raise Conflict('native and v8 heads diverged')
        position = Position(identity, branch, node, revision, head, snapshot['revision'], snapshot['delivery_revision'])
        return position, snapshot

    def position(self, branch='main'):
        """Read both baselines in the same snapshot, without retaining a lock."""
        with _transaction(self.db):
            return self._read(branch)[0]

    def _check(self, expected):
        if not isinstance(expected, Position) or self._read(expected.branch)[0] != expected:
            raise Conflict('stale native/v8 position')

    def start(self, state, create):
        """Start main and call create(store, branch) once in the same transaction."""
        with _transaction(self.db, write=True):
            timeline.start(self.db, state)
            self.db.execute('''CREATE TABLE v8_native_nodes (
                node INTEGER PRIMARY KEY REFERENCES nodes(id), head TEXT NOT NULL)''')
            create(self.store, 'main')
            result, _ = self._read('main', insert=True)
            if result.node != 0 or result.native_revision != 0 or result.revision != 0:
                raise Conflict('expected paired initial states')
            return result

    def run(self, prepare, *, branch='main'):
        """Call prepare(position) -> (native turn, publish callback) outside SQL."""
        if self.db.in_transaction:
            raise ValueError('cannot prepare inside a transaction')
        expected = self.position(branch)
        turn, publish = prepare(expected)
        if self.db.in_transaction:
            raise ValueError('prepare left an open transaction')
        return self.play(turn, publish, expected=expected)

    def play(self, turn, publish, *, expected, agent_version=None):
        """Append a native turn and invoke publish(store, branch, expected_revision).

        Exactly one ordinary v8 publication is required. Callback return values
        (possibly containing private events) never enter the native turn.
        """
        with _transaction(self.db, write=True):
            self._check(expected)
            branch = expected.branch
            node = timeline.play(self.db, turn, branch=branch, agent_version=agent_version)
            publish(self.store, branch, expected.revision)
            result, _ = self._read(branch, insert=True)
            if (result.node != node or result.native_revision != expected.native_revision + 1
                    or result.revision != expected.revision + 1
                    or result.delivery_revision != expected.delivery_revision):
                raise Conflict('expected one paired publication')
            return result

    def _target(self, current, node):
        if type(node) is not int or not self.db.execute(
                timeline.ANCESTORS + 'SELECT 1 FROM path WHERE id=?', (current.node, node)).fetchone():
            raise ValueError('node not on this branch')
        return self._anchor(node)

    def settle(self, runtime, token, proposal, *, expected, audience='isolated'):
        """Pair a late reply with a management step, not a second game turn.

        Inference must already have completed. A rejected proposal can still
        publish a retry/fault record; persist its corresponding anchor before
        propagating the error. An acknowledgement alone never advances a head.
        """
        if runtime.branch != expected.branch or runtime.store is not self.store:
            raise Conflict('foreign delivery target')
        failure = None
        with _transaction(self.db, write=True):
            self._check(expected)
            try:
                runtime.reply(token, proposal, audience=audience)
            except (ValueError, PermissionError) as exc:
                failure = exc
            current = self.store.load(expected.branch)
            if current['revision'] == expected.revision:
                result = expected
            else:
                if (current['revision'] != expected.revision + 1 or
                        current['delivery_revision'] != expected.delivery_revision):
                    raise Conflict('expected exactly one semantic settlement')
                snapshot = timeline.load(self.db, expected.node)
                snapshot['step'] += 1
                timeline.append(self.db, snapshot, branch=expected.branch)
                result = self._read(expected.branch, insert=True)[0]
        if failure is not None:
            raise failure
        return result

    def fork(self, new_branch, *, expected, activate=False):
        """Share only the current pair. Fork-then-rewind would retain a future tip."""
        with _transaction(self.db, write=True):
            self._check(expected)
            timeline.mark(self.db, new_branch, expected.node, branch=True, activate=activate)
            self.store.fork(expected.branch, new_branch, expected.revision)
            return self._read(new_branch)[0]

    def rewind(self, node, *, expected):
        """Move both heads; the store advances delivery authority even on ABA."""
        with _transaction(self.db, write=True):
            self._check(expected)
            head = self._target(expected, node)
            timeline.move(self.db, node, branch=expected.branch)
            self.store.rewind(expected.branch, head, expected.revision)
            return self._read(expected.branch)[0]

    def replay(self, branch='main', *, node=None):
        """Trusted replay only: (native state, private store snapshot), no execution."""
        with _transaction(self.db):
            current, snapshot = self._read(branch)
            if node is None:
                node = current.node
            else:
                snapshot = self.store.load(branch, head=self._target(current, node))
            return timeline.load(self.db, node), snapshot
