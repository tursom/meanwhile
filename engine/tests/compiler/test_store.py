"""Program persistence in isolated, native SQLite timelines."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest

import timeline
from runtime.store import ARTIFACT, CONTENT, EXEC, META, Conflict, TimelineStore


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('PRAGMA foreign_keys=ON')
        self.store = TimelineStore(self.db)
        self.db.execute('CREATE TABLE host (step INTEGER)')
        self.state = {'A': {'fields': {'n': 1, 'nullable': None}}, 'B': {'items': [1, True]}}
        self.meta = {'scopes': [{'id': 'A', 'gen': 2}, {'id': 'B', 'gen': 1}]}
        self.pending = {'pending': {'k': {'frozen': ['x'], 'timestamp': 77}}}
        self.start = self.store.create('main', 'plan', self.state, {}, self.meta)

    def counts(self):
        return tuple(self.db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                     for table in ('nodes', 'branches', 'tags', 'cas_objects'))

    def test_independent_roots_no_mutable_aliases(self):
        start = self.start
        self.assertEqual(start['revision'], 0)
        self.assertEqual(start['artifact'], 'plan')
        start['state']['B']['items'].append('not persisted')
        self.assertEqual(self.store.load('main')['state'], self.state)
        pending = self.store.publish('main', 0, {}, self.pending, self.meta, changed=[])
        self.assertEqual(pending['scope_map_root'], start['scope_map_root'])
        self.assertEqual(pending['meta_root'], start['meta_root'])
        self.assertNotEqual(pending['execution_root'], start['execution_root'])
        self.pending['pending']['k']['frozen'].clear()
        self.assertEqual(pending['execution']['pending']['k']['frozen'], ['x'])
        moved = self.store.publish('main', 1, {'A': {'': None, 'n': 3}, 'B': object()},
                                   pending['execution'], self.meta, changed={'A'})
        self.assertEqual(moved['state'], {'A': {'': None, 'n': 3}, 'B': self.state['B']})
        self.assertEqual(moved['scope_roots']['B'], start['scope_roots']['B'])
        self.assertNotEqual(moved['scope_roots']['A'], start['scope_roots']['A'])
        self.assertEqual(moved['execution_root'], pending['execution_root'])
        self.assertEqual(moved['delivery_revision'], start['delivery_revision'])
        self.assertEqual(self.store.load('main', head=start['head'])['state'], self.state)

    def test_scope_identity_changes_and_removal(self):
        meta = {'scopes': [{'id': 'A', 'gen': 3}, {'id': 'B', 'gen': 1}]}
        with self.assertRaisesRegex(ValueError, 'generation'):
            self.store.publish('main', 0, {}, {}, meta, changed=[])
        updated = self.store.publish('main', 0, self.state, {}, meta, changed=['A'])
        self.assertEqual(updated['scope_roots'], self.start['scope_roots'])
        self.assertNotEqual(updated['scope_map_root'], self.start['scope_map_root'])
        self.assertNotEqual(updated['meta_root'], self.start['meta_root'])
        next_meta = {'scopes': [meta['scopes'][1]]}
        removed = self.store.publish('main', 1, {'C': {}}, {}, next_meta, changed={'A', 'C'})
        self.assertEqual(removed['state'], {'B': self.state['B'], 'C': {}})
        reset = self.store.publish('main', 2, {}, {}, {})
        self.assertEqual(reset['state'], {})
        self.assertEqual(self.store.load('main', head=updated['head'])['meta'], meta)

    def test_fork_pending_rewind_aba_and_history(self):
        pending = self.store.publish('main', 0, self.state, self.pending, self.meta)
        before = self.counts()
        child = self.store.fork('main', 'child', 1)
        self.assertEqual(self.counts(), (before[0], before[1] + 1, *before[2:]))
        self.assertEqual(child['execution'], self.pending)
        self.assertEqual(child['head'], pending['head'])
        self.assertNotEqual(child['delivery_revision'], pending['delivery_revision'])
        self.assertEqual(self.store.load('main'), pending)
        answer = {'receipts': {'k': 'accepted'}}
        done = self.store.publish('main', 1, {'A': {'n': 2}}, answer, self.meta, changed=['A'])
        self.assertEqual(self.store.load('child'), child)
        self.assertEqual(self.store.history('main'), [done['head'], pending['head'], self.start['head']])
        for action in (lambda: self.store.load('child', head=done['head']),
                       lambda: self.store.rewind('child', done['head'], child['revision'])):
            with self.assertRaises(ValueError):
                action()
        undone = self.store.rewind('main', pending['head'], 2)
        self.assertEqual(undone['execution'], self.pending)
        self.assertEqual(undone['revision'], 3)
        self.assertNotEqual(undone['delivery_revision'], child['delivery_revision'])
        self.assertEqual(self.store.history('main'), [pending['head'], self.start['head']])
        archived = self.store.load('main', head=done['head'])
        self.assertEqual(archived['execution'], answer)
        self.assertEqual(archived['delivery_revision'], -1)
        again = self.store.publish('main', 3, done['state'], answer, self.meta)
        self.assertNotEqual(again['head'], done['head'])
        for key in ('scope_map_root', 'meta_root', 'execution_root'):
            self.assertEqual(again[key], done[key])
        self.assertNotEqual(again['delivery_revision'], done['delivery_revision'])
        for stale in (2, archived['revision'], True, None, 4.0):
            with self.assertRaises(Conflict):
                self.store.publish('main', stale, {}, {}, {})
            with self.assertRaises(Conflict):
                self.store.fork('main', 'stale', stale)
            with self.assertRaises(Conflict):
                self.store.rewind('main', self.start['head'], stale)
        before_capture = self.store.rewind('child', self.start['head'], child['revision'])
        self.assertEqual(before_capture['execution'], {})
        same = self.store.rewind('child', self.start['head'], before_capture['revision'])
        self.assertNotEqual(same['delivery_revision'], before_capture['delivery_revision'])
        self.assertEqual(self.store.load('main'), again)

    def test_nested_atomicity_and_namespace(self):
        db = self.db
        self.assertFalse(db.in_transaction)
        self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (timeline.DB_VERSION,))
        self.assertTrue(db.execute('SELECT 1 FROM cas_objects').fetchone())
        self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'v8_%'").fetchone())
        before = self.counts()
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT INTO host VALUES (1)')
        result = self.store.publish('main', 0, {'new': {}}, self.pending, {})
        self.store.fork('main', 'temp', 1)
        self.store.rewind('main', self.start['head'], 1)
        self.assertTrue(db.in_transaction)
        db.rollback()
        self.assertEqual(self.counts(), before)
        self.assertEqual(db.execute('SELECT * FROM host').fetchall(), [])
        self.assertEqual(self.store.load('main'), self.start)
        with self.assertRaises(ValueError):
            self.store.load('main', head=result['head'])
        db.execute('INSERT INTO host VALUES (2)')
        db.execute("""CREATE TEMP TRIGGER fail_move AFTER UPDATE ON branches
                      BEGIN SELECT RAISE(ABORT, 'late failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'late failure'):
            self.store.publish('main', 0, {'new': {}}, self.pending, {})
        self.assertTrue(db.in_transaction)
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.store.load('main'), self.start)
        db.execute('DROP TRIGGER fail_move')
        retry = self.store.publish('main', 0, {'new': {}}, self.pending, {})
        db.commit()
        self.assertEqual(result, retry)
        self.assertEqual(db.execute('SELECT * FROM host').fetchall(), [(2,)])
        self.assertEqual(TimelineStore(db).load('main'), retry)

    def test_duplicate_or_invalid_writes_leave_no_objects(self):
        before = self.counts()
        with self.assertRaises(Conflict):
            self.store.create('main', 'another', {'X': {}}, self.pending, {})
        with self.assertRaises(Conflict):
            self.store.fork('main', 'main', 0)
        for bad in (float('nan'), {1: 'key'}, (1,), object()):
            with self.assertRaises(ValueError):
                self.store.publish('main', 0, {'A': {'item': bad}}, self.pending, {})
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.store.load('main'), self.start)

    def test_corruption_detected_even_with_warm_cache(self):
        db = self.db
        view = timeline.reader(db, 0)
        for field in (ARTIFACT, EXEC, META, CONTENT + 'A'):
            with self.subTest(root=field):
                node = view.store._node(bytes.fromhex(view.root))
                while node.key != field:
                    node = view.store._node(node.left if field < node.key else node.right)
                key = node.value
                data, = db.execute('SELECT data FROM cas_objects WHERE digest=?', (key,)).fetchone()
                self.store.load('main')
                db.execute('UPDATE cas_objects SET data=zeroblob(120) WHERE digest=?', (key,))
                db.commit()
                with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                    self.store.load('main')
                db.execute('DELETE FROM cas_objects WHERE digest=?', (key,))
                with self.assertRaisesRegex(ValueError, 'Missing CAS'):
                    self.store.load('main')
                db.rollback()
                db.execute('UPDATE cas_objects SET data=? WHERE digest=?', (data, key))
                db.commit()
                self.assertEqual(self.store.load('main'), self.start)
        db.execute("UPDATE save_identity SET id='corrupted'")
        with self.assertRaisesRegex(Conflict, 'identity'):
            self.store.load('main')
        db.rollback()
        self.store.publish('main', 0, self.state, {}, self.meta)
        db.execute("UPDATE nodes SET snapshot=json_set(snapshot,'$.sha256','bad') WHERE id=1")
        with self.assertRaisesRegex(ValueError, '校验'):
            self.store.load('main')

    def test_small_write_reuses_paths_and_canonical_order(self):
        state = {f's{i}': {'n': i, 'fields': {'b': 2, 'a': 1}} for i in range(500)}
        first = self.store.create('large', 'plan', state, {}, {})
        before = self.counts()[-1]
        trace = []
        self.db.set_trace_callback(trace.append)
        changed = self.store.publish('large', first['revision'], {'s1': {'fields': {'a': 1, 'b': 2}, 'n': -1}},
                                     {}, {}, changed={'s1'})
        self.db.set_trace_callback(None)
        self.assertLess(self.counts()[-1] - before, 50)
        self.assertLess(sum('INSERT INTO cas_objects' in s for s in trace), 50)
        self.assertLess(sum('FROM cas_objects' in s for s in trace), 50)
        state['s1']['n'] = -1
        rebuilt = self.store.create('rebuilt', 'plan', dict(reversed(state.items())), {}, {})
        self.assertEqual(changed['scope_map_root'], rebuilt['scope_map_root'])
        self.assertEqual(first['scope_roots']['s499'], changed['scope_roots']['s499'])

    def test_cold_reopen_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'isolated.sqlite'
            with closing(sqlite3.connect(path, autocommit=True)) as db:
                store = TimelineStore(db)
                identity = store.save_id
                self.assertNotEqual(identity, self.store.save_id)
                first = store.create('main', 'plan', self.state, {}, self.meta)
                second = store.publish('main', 0, {'B': {'text': 'abc' * 5000}}, self.pending,
                                       self.meta, changed=['B'])
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
                db.row_factory = sqlite3.Row
                store = TimelineStore(db)
                self.assertEqual(store.save_id, identity)
                self.assertEqual(store.history('main'), [second['head'], first['head']])
                self.assertEqual(store.load('main'), second)
                self.assertEqual(store.load('main', head=first['head'])['state'], self.state)
                self.assertEqual(db.total_changes, 0)

    def test_missing_parent_fails_closed_without_foreign_keys(self):
        self.store.publish('main', 0, {}, self.pending, {})
        self.db.execute('PRAGMA foreign_keys=OFF')
        self.db.execute('DELETE FROM nodes WHERE id=?', (self.start['head'],))
        self.db.commit()
        cold = TimelineStore(self.db)
        with self.assertRaisesRegex(ValueError, '父链'):
            cold.load('main')
        with self.assertRaisesRegex(ValueError, '父链'):
            cold.publish('main', 1, {}, {}, {})

    def test_stale_wal_transaction_does_not_overwrite_winner(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'stale.sqlite'
            with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(path)) as peer:
                db.execute('PRAGMA journal_mode=WAL')
                first = TimelineStore(db)
                first.create('main', 'plan', self.state, {}, self.meta)
                other = TimelineStore(peer)
                db.execute('BEGIN')
                baseline = first.load('main')
                winner = other.publish('main', 0, self.state, self.pending, self.meta)
                with self.assertRaises(Conflict):
                    first.publish('main', baseline['revision'], {}, {}, {})
                self.assertTrue(db.in_transaction)
                db.rollback()
                self.assertEqual(first.load('main'), winner)

    def test_two_connections_one_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'race.sqlite'
            ready = Barrier(2, timeout=10)

            def attempt(n):
                with closing(sqlite3.connect(path)) as db:
                    store = TimelineStore(db)
                    baseline = store.load('main')
                    ready.wait()
                    try:
                        return store.publish('main', baseline['revision'], {'A': {'n': n}}, {'n': n}, {})
                    except Conflict:
                        return None

            with closing(sqlite3.connect(path)) as db:
                store = TimelineStore(db)
                start = store.create('main', 'plan', {}, {}, {})
                with ThreadPoolExecutor(2) as workers:
                    winners = [x for x in workers.map(attempt, (1, 2)) if x]
                self.assertEqual(len(winners), 1)
                self.assertEqual(store.load('main'), winners[0])
                self.assertEqual(store.history('main'), [winners[0]['head'], start['head']])
                self.assertEqual(db.execute('SELECT count(*) FROM nodes').fetchone()[0], 2)
