"""Opt-in native/v8 pairing, using real native turns in isolated SQLite slots."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import state
import timeline
from runtime_v8 import Access, Conflict
from runtime_v8.native import NativeTimeline
from runtime_v8.persistent import PersistentRuntime
from runtime_v8.tasks import Contract

from .test_compilation import approve, compile_fixture, fixture


PRIVATE = 'private-evidence-123'


def turn(text='wait'):
    return dict(input=text, narration='A minute passes.', minutes=1)


def create(store, branch):
    return store.create(branch, 'a' * 64, {'s': {'secret': PRIVATE}}, {}, {})


def publish(store, branch, revision):
    return store.publish(branch, revision, {'s': {'secret': PRIVATE, 'value': revision + 1}},
                         {'pending': [PRIVATE]}, {'event': branch})


class NativeTest(unittest.TestCase):
    def connect(self, path=':memory:'):
        db = sqlite3.connect(path, timeout=0)
        self.addCleanup(db.close)
        db.execute('PRAGMA foreign_keys=ON')
        return db

    def setUp(self):
        self.db = self.connect()
        timeline.schema(self.db)
        self.db.commit()
        self.root = state.initial(seed=1)

    def start(self):
        self.bridge = NativeTimeline(self.db)
        return self.bridge.start(self.root, create)

    def test_native_only_unchanged(self):
        def tables():
            return list(self.db.execute('SELECT name FROM sqlite_master ORDER BY name'))

        before = tables()
        with self.db:
            timeline.start(self.db, self.root)
            node = timeline.play(self.db, turn())
            timeline.mark(self.db, 'side', node, branch=True)
            timeline.move(self.db, 0)
        self.assertEqual(tables(), before)
        self.assertFalse(any('v8' in name for name, in before))
        self.assertEqual(timeline.load(self.db, node), state.advance(self.root, turn()))
        self.assertEqual(timeline.active(self.db)[:2], ('side', 0))

    def test_start_failure_and_retry(self):
        bridge = NativeTimeline(self.db)
        before = list(self.db.iterdump())

        def fail(store, branch):
            create(store, branch)
            self.assertEqual(timeline.position(self.db, branch)[1], 0)
            raise RuntimeError('abort')

        with self.assertRaisesRegex(RuntimeError, 'abort'):
            bridge.start(self.root, fail)
        self.assertEqual(list(self.db.iterdump()), before)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(bridge.start(self.root, create).node, 0)

    def test_native_readers_and_private_replay(self):
        root = self.start()
        current = self.bridge.play(turn(), publish, expected=root)
        self.assertEqual(current.node, 1)
        self.assertEqual(self.db.execute('PRAGMA user_version').fetchone()[0], timeline.DB_VERSION)
        bridge = NativeTimeline(self.db)
        self.assertEqual(bridge.position(), current)
        before = self.db.total_changes
        with patch.object(timeline, 'play', side_effect=AssertionError), \
                patch.object(state, 'advance', side_effect=AssertionError):
            native, private = bridge.replay()
            start, initial = bridge.replay(node=0)
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual((initial['head'], private['head']), (root.head, current.head))
        self.assertEqual(start, self.root)
        self.assertEqual(native, state.advance(start, turn()))
        self.assertIn(PRIVATE, repr(private))
        public = [native, timeline.window(self.db, 1, context=True), list(timeline.summaries(self.db)),
                  list(timeline.history(self.db, 1, -1)), list(self.db.execute('SELECT snapshot FROM nodes'))]
        for secret in (PRIVATE, current.head, root.head):
            self.assertNotIn(secret, repr(public))

    def test_play_rollback_in_caller_transaction(self):
        root = self.start()
        self.db.execute('BEGIN IMMEDIATE')
        timeline.mark(self.db, 'keep', 0, branch=False)
        before = list(self.db.iterdump())

        def fail(store, branch, revision):
            self.assertEqual(timeline.position(self.db, branch)[1], 1)
            publish(store, branch, revision)
            raise RuntimeError('abort')

        with self.assertRaisesRegex(RuntimeError, 'abort'):
            self.bridge.play(turn(), fail, expected=root)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(list(self.db.iterdump()), before)
        with self.assertRaises(Conflict):
            self.bridge.play(turn(), Mock(), expected=root)
        self.assertEqual(list(self.db.iterdump()), before)
        self.bridge.play(turn(), publish, expected=root)
        self.db.rollback()
        self.assertEqual(self.bridge.position(), root)
        self.assertEqual(list(self.db.execute('SELECT * FROM tags')), [])

    def test_runtime_semantics_cannot_call_model_under_lock(self):
        ir, report = compile_fixture(*fixture('redstone'))
        meta = ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        routes = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        access = Access(approve(ir), refs, refs, routes)
        contracts = {ref: Contract(ref, Mock()) for ref in access.trust.contracts}
        world, mick = (report['instances'][key] for key in ('reality', 'mick'))
        f = world['slots']
        commands = [dict(op='assign', scope=world['scope'], fields={f['salience']: 88,
                        f['sensory_surprise']: 85, f['posture']: 3}),
                    dict(op='window', scope=mick['scope'], routes=[1], arbitration='a0')]
        bridge = NativeTimeline(self.db)
        root = bridge.start(self.root, lambda s, b: PersistentRuntime.create(ir, lambda: access, s, b))
        host = Mock()

        def commit(store, branch, revision, **options):
            runtime = PersistentRuntime.open(ir, lambda: access, store, branch, contracts=contracts)
            return runtime.commit(commands, expected_revision=revision, **options)

        with self.assertRaisesRegex(RuntimeError, 'transaction'):
            bridge.play(turn(), lambda *args: commit(*args, host=host), expected=root)
        host.infer.assert_not_called()
        self.assertEqual(bridge.position(), root)
        captured = bridge.play(turn(), lambda *args: commit(*args, defer=True), expected=root)
        self.assertTrue(bridge.replay()[1]['execution']['pending'])
        side = bridge.fork('side', expected=captured)
        self.assertNotEqual(side.delivery_revision, captured.delivery_revision)
        bridge.rewind(root.node, expected=captured)
        self.assertFalse(bridge.replay()[1]['execution']['pending'])
        self.assertTrue(bridge.replay('side')[1]['execution']['pending'])

    def test_fork_from_delta_rewind_and_replay(self):
        root = self.start()
        one = self.bridge.play(turn(), publish, expected=root)
        side = self.bridge.fork('side', expected=one, activate=True)
        self.assertEqual(side.head, one.head)
        self.assertEqual(timeline.active(self.db)[:2], ('side', one.node))
        two = self.bridge.play(turn(), publish, expected=one)
        with self.assertRaises(ValueError):
            self.bridge.store.load('side', head=two.head)
        side = self.bridge.play(turn('side'), publish, expected=side)
        self.assertEqual(self.bridge.position(), two)
        with self.assertRaises(ValueError):
            self.bridge.rewind(side.node, expected=two)
        with self.assertRaises(ValueError):
            self.bridge.replay('side', node=two.node)
        restored = self.bridge.rewind(one.node, expected=two)
        self.assertEqual(restored.head, one.head)
        self.assertGreater(restored.delivery_revision, two.delivery_revision)
        self.assertGreater(restored.revision, two.revision)
        self.assertEqual(self.bridge.replay('side', node=one.node)[0], self.bridge.replay()[0])
        self.assertEqual(self.bridge.position('side'), side)
        with self.assertRaises(Conflict):
            self.bridge.play(turn(), publish, expected=one)
        self.assertEqual(self.bridge.rewind(0, expected=restored).head, root.head)

    def test_mark_and_move_rollback_including_promotion_and_checkout(self):
        root = self.start()
        current = self.bridge.play(turn(), publish, expected=root)
        before = list(self.db.iterdump())
        store = self.bridge.store

        def abort_after(method):
            def fail(*args):
                method(*args)
                raise RuntimeError('abort')
            return fail

        with patch.object(store, 'fork', abort_after(store.fork)), self.assertRaises(RuntimeError):
            self.bridge.fork('side', expected=current, activate=True)
        self.assertEqual(list(self.db.iterdump()), before)
        with patch.object(store, 'rewind', abort_after(store.rewind)), self.assertRaises(RuntimeError):
            self.bridge.rewind(0, expected=current)
        self.assertEqual(list(self.db.iterdump()), before)

    def test_prepare_outside_lock_rechecks_after_concurrent_writer(self):
        directory = self.enterContext(TemporaryDirectory())
        path = Path(directory) / 'slot.sqlite'
        db = self.connect(path)
        timeline.schema(db)
        db.commit()
        first = NativeTimeline(db)
        root = first.start(self.root, create)
        other = NativeTimeline(self.connect(path))
        stale = Mock()

        def prepare(position):
            self.assertEqual(position, root)
            self.assertFalse(db.in_transaction)
            other.play(turn('winner'), publish, expected=root)
            return turn('stale'), stale

        with self.assertRaises(Conflict):
            first.run(prepare)
        stale.assert_not_called()
        self.assertEqual(first.replay()[0]['turn']['input'], 'winner')
        self.assertEqual(first.run(lambda pos: (turn(), publish)).node, 2)
        db.execute('BEGIN IMMEDIATE')
        with self.assertRaises(ValueError):
            first.run(stale)
        stale.assert_not_called()

    def test_out_of_band_changes_fail_closed(self):
        root = self.start()
        with self.db:
            timeline.move(self.db, root.node, branch='main')
        with self.assertRaises(Conflict):
            self.bridge.play(turn(), publish, expected=root)
        self.db.execute('BEGIN')
        timeline.play(self.db, turn())
        with self.assertRaises(Conflict):
            self.bridge.position()
        self.db.rollback()
        publish(self.bridge.store, 'main', root.revision)
        with self.assertRaises(Conflict):
            self.bridge.replay()
