"""The ordinary timeline owns all program state, including moves and exports."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import state
import timeline
from runtime import Access, Conflict
from runtime.persistent import PersistentRuntime
from runtime.store import PREFIX, TimelineStore
from runtime.tasks import Contract

from .test_compilation import approve, compile_fixture, fixture


PRIVATE = 'private-evidence-123'


def turn(text='wait'):
    return dict(input=text, narration='A minute passes.', minutes=1)


def create(store):
    return store.create('main', 'a' * 64, {'s': {'secret': PRIVATE}}, {}, {})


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
        self.store = TimelineStore(self.db)

    def start(self):
        with self.store.bind():
            timeline.start(self.db, self.root)
            return create(self.store)

    def play(self, revision, branch='main'):
        with self.store.bind(branch, expected_revision=revision):
            node = timeline.play(self.db, turn(branch), branch=branch)
            result = publish(self.store, branch, revision)
            self.assertEqual(result['head'], node)
            return result

    def test_native_only_unchanged(self):
        with self.db:
            timeline.start(self.db, self.root)
            node = timeline.play(self.db, turn())
            timeline.mark(self.db, 'side', node, branch=True)
            timeline.move(self.db, 0)
        self.assertEqual(list(timeline.reader(self.db, node).items(PREFIX)), [])
        self.assertEqual(timeline.load(self.db, node), state.advance(self.root, turn()))
        self.assertEqual(timeline.active(self.db)[:2], ('side', 0))

    def test_start_failure_and_retry(self):
        before = list(self.db.iterdump())
        with self.assertRaisesRegex(RuntimeError, 'abort'), self.store.bind():
            timeline.start(self.db, self.root)
            create(self.store)
            self.assertEqual(timeline.position(self.db, 'main')[1], 0)
            raise RuntimeError('abort')
        self.assertEqual(list(self.db.iterdump()), before)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.start()['head'], 0)

    def test_native_readers_and_private_replay(self):
        tables = list(self.db.execute('SELECT name FROM sqlite_master ORDER BY name'))
        root = self.start()
        current = self.play(0)
        self.assertEqual(list(self.db.execute('SELECT name FROM sqlite_master ORDER BY name')), tables)
        self.assertEqual(timeline.active(self.db), ('main', 1, 1))
        self.assertEqual(timeline.position(self.db, 'main'), ('main', 1, (self.store.save_id, 1)))
        self.assertEqual(self.db.execute('PRAGMA user_version').fetchone()[0], timeline.DB_VERSION)
        store = TimelineStore(self.db)
        before = self.db.total_changes
        with patch.object(timeline, 'play', side_effect=AssertionError), \
                patch.object(state, 'advance', side_effect=AssertionError):
            native, private = timeline.load(self.db, 1), store.load('main')
            start, initial = timeline.load(self.db, 0), store.load('main', head=0)
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(initial['state'], root['state'])
        self.assertEqual(private, current)
        self.assertEqual(start, self.root)
        self.assertEqual(native, state.advance(start, turn('main')))
        self.assertIn(PRIVATE, repr(private))
        public = [native, timeline.window(self.db, 1, context=True), list(timeline.summaries(self.db)),
                  list(timeline.history(self.db, 1, -1)), list(self.db.execute('SELECT snapshot FROM nodes'))]
        for secret in (PREFIX, PRIVATE, current['scope_map_root'], root['artifact']):
            self.assertNotIn(secret, repr(public))

    def test_native_append_play_export_and_undo(self):
        initial = self.start()
        with self.store.bind(expected_revision=0):
            node = timeline.append(self.db, state.advance(self.root, turn()))
            updated = publish(self.store, 'main', 0)
        with self.db:
            tip = timeline.play(self.db, turn())  # no program write: inherit the entire namespace
        self.assertEqual((node, tip), (1, 2))
        self.assertEqual(self.store.history('main'), [2, 1, 0])
        dest = self.connect()
        with dest:
            timeline.schema(dest)
            timeline.export(self.db, dest, tip)
        other = TimelineStore(dest)
        self.assertNotEqual(other.save_id, self.store.save_id)
        for store in (self.store, other):
            for head, expected in ((0, initial), (1, updated), (2, updated)):
                snapshot = store.load('main', head=head)
                for key in ('state', 'execution', 'meta', 'artifact'):
                    self.assertEqual(snapshot[key], expected[key])
        with self.db:
            timeline.move(self.db, 0)
        self.assertEqual(self.store.load('main')['state'], initial['state'])
        self.assertEqual(other.load('main')['state'], updated['state'])

    def test_play_rollback_in_caller_transaction(self):
        root = self.start()
        self.db.execute('BEGIN IMMEDIATE')
        timeline.mark(self.db, 'keep', 0, branch=False)
        before = list(self.db.iterdump())
        with self.assertRaisesRegex(RuntimeError, 'abort'), self.store.bind(expected_revision=0):
            timeline.play(self.db, turn())
            publish(self.store, 'main', 0)
            raise RuntimeError('abort')
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(list(self.db.iterdump()), before)
        for count in (0, 2):
            with self.assertRaises(Conflict), self.store.bind(expected_revision=0):
                timeline.play(self.db, turn())
                for _ in range(count):
                    publish(self.store, 'main', 0)
            self.assertEqual(list(self.db.iterdump()), before)
        self.play(0)
        self.db.rollback()
        self.assertEqual(self.store.load('main'), root)
        self.assertEqual(list(self.db.execute('SELECT * FROM tags')), [])

    def test_binding_cannot_rewrite_existing_node_or_publish_twice(self):
        self.start()
        self.play(0)
        before = list(self.db.iterdump())
        with self.assertRaises(Conflict), self.store.bind(expected_revision=1):
            timeline.move(self.db, 0)
            publish(self.store, 'main', 1)
        with self.assertRaises(Conflict), self.store.bind(expected_revision=1):
            timeline.play(self.db, turn())
            publish(self.store, 'main', 1)
            timeline.play(self.db, turn())
        with self.assertRaises(Conflict), self.store.bind(expected_revision=1):
            timeline.play(self.db, turn())
            self.db.execute('SAVEPOINT attempt')
            publish(self.store, 'main', 1)
            self.db.execute('ROLLBACK TO attempt')
            self.db.execute('RELEASE attempt')
        self.assertEqual(list(self.db.iterdump()), before)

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
        with self.store.bind():
            timeline.start(self.db, self.root)
            rt = PersistentRuntime.create(ir, lambda: access, self.store, contracts=contracts)
        host = Mock()
        with self.assertRaisesRegex(RuntimeError, 'transaction'), self.store.bind(expected_revision=0):
            timeline.play(self.db, turn())
            rt.commit(commands, expected_revision=0, host=host)
        host.infer.assert_not_called()
        self.assertEqual(rt.head, 0)
        with self.store.bind(expected_revision=0):
            timeline.play(self.db, turn())
            rt.commit(commands, expected_revision=0, defer=True)
        with self.db:
            timeline.mark(self.db, 'side', 1, branch=True, activate=False)
            timeline.move(self.db, 0)
        self.assertFalse(self.store.load('main')['execution']['pending'])
        self.assertTrue(self.store.load('side')['execution']['pending'])

    def test_fork_from_delta_rewind_and_replay(self):
        self.start()
        with self.db:
            timeline.play(self.db, turn())
        side = self.store.fork('main', 'side', 1, activate=True)
        self.assertEqual(side['head'], 1)
        self.assertEqual(timeline.active(self.db)[:2], ('side', 1))
        two = self.play(1)
        with self.assertRaises(ValueError):
            self.store.load('side', head=two['head'])
        side = self.play(0, 'side')
        with self.assertRaises(ValueError):
            self.store.rewind('main', side['head'], 2)
        restored = self.store.rewind('main', 1, 2)
        self.assertNotEqual(restored['delivery_revision'], two['delivery_revision'])
        self.assertEqual(restored['revision'], 3)
        self.assertEqual(self.store.load('side', head=1)['state'], restored['state'])
        self.assertEqual(self.store.load('side'), side)
        with self.assertRaises(Conflict):
            self.play(1)
        self.assertEqual(self.store.rewind('main', 0, 3)['head'], 0)

    def test_mark_and_move_rollback_including_promotion_and_checkout(self):
        self.start()
        with self.db:
            timeline.play(self.db, turn())
        before = list(self.db.iterdump())

        def abort_after(method):
            def fail(*args, **kwargs):
                method(*args, **kwargs)
                raise RuntimeError('abort')
            return fail

        with patch.object(timeline, 'mark', abort_after(timeline.mark)), self.assertRaises(RuntimeError):
            self.store.fork('main', 'side', 1, activate=True)
        self.assertEqual(list(self.db.iterdump()), before)
        with patch.object(timeline, 'move', abort_after(timeline.move)), self.assertRaises(RuntimeError):
            self.store.rewind('main', 0, 1)
        self.assertEqual(list(self.db.iterdump()), before)

    def test_stale_writer_rejected_before_play(self):
        directory = self.enterContext(TemporaryDirectory())
        path = Path(directory) / 'slot.sqlite'
        self.db = self.connect(path)
        self.store = TimelineStore(self.db)
        self.start()
        other = TimelineStore(self.connect(path))
        revision = other.load('main')['revision']
        self.play(0)
        with self.assertRaises(Conflict), other.bind(expected_revision=revision):
            self.fail('stale writer entered binding')
        with self.db:
            timeline.move(self.db, 1, branch='main')
        with self.assertRaises(Conflict):
            self.play(1)
        self.assertEqual(self.store.history('main'), [1, 0])
