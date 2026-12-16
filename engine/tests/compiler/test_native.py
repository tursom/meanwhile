"""Standalone program lineage and the boundary with real, disposable native stories."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from native_db import temporary
import state
import timeline
from runtime import Access, Conflict
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
from runtime.store import PREFIX, TimelineStore
from runtime.tasks import Contract

from .test_compilation import approve, compile_fixture, fixture
from .test_store import BoundStoryTest


PRIVATE = 'private-evidence-123'


class NativeStoryTest(BoundStoryTest):
    def test_native_only_unchanged(self):
        root = state.initial(seed=1)
        turn = dict(input='wait', narration='A minute passes.', minutes=1)
        self.db.start_facts(root)
        node = timeline.play(self.db, turn)
        timeline.mark(self.db, 'side', node, branch=True)
        timeline.move(self.db, 0)
        self.assertEqual(list(timeline.reader(self.db, node).items(PREFIX)), [])
        self.assertEqual(self.db.read(node), state.advance(root, turn))
        self.assertEqual(timeline.active(self.db)[:2], ('side', 0))
        with self.assertRaises(PermissionError):
            ProgramStore(self.path)

    def test_native_readers_and_private_replay(self):
        self.start(initial={'s0': dict(selections={'f3': {'secret': PRIVATE}})})
        root = self.store.load('main')
        opening = self.private(0)
        self.play('first')
        current = self.store.load('main')
        self.assertEqual(timeline.active(self.db), ('main', 1, 1))
        self.assertEqual(timeline.position(self.db, 'main'), ('main', 1, (self.store.save_id, 1)))
        store = TimelineStore(self.db)
        before = self.db.info()
        with patch.object(self.db, 'play', side_effect=AssertionError), \
                patch.object(state, 'advance', side_effect=AssertionError):
            native, private = self.db.read(1), store.load('main')
            start, initial = self.db.read(0), self.private(0)
        self.assertEqual(self.db.info(), before)
        self.assertEqual(initial, opening)
        self.assertEqual(private, current)
        self.assertEqual(start, state.initial(seed=1))
        turn = dict(input='file', narration='Filed.', minutes=1)
        self.assertEqual(native, state.advance(start, turn))
        self.assertIn(PRIVATE, repr(private))
        public = [native, timeline.window(self.db, 1, context=True), list(timeline.summaries(self.db)),
                  list(timeline.history(self.db, 1, -1)), list(timeline.nodes(self.db))]
        for secret in (PREFIX, PRIVATE, timeline.reader(self.db, 1).root, root['artifact']):
            self.assertNotIn(secret, repr(public))

    def test_native_append_play_export_and_undo(self):
        self.start()
        initial = self.store.load('main')
        node = self.play('one')['result']['node']
        updated = self.store.load('main')
        tip = self.play('two')['result']['node']
        self.assertEqual((node, tip), (1, 2))
        self.assertEqual([n for n, _ in timeline.ancestors(self.db, tip)], [2, 1, 0])
        dest = self.enterContext(closing(temporary()))
        timeline.export(self.db, dest, tip)
        other = TimelineStore(dest)
        self.assertNotEqual(other.save_id, self.store.save_id)
        for db, store in ((self.db, self.store), (dest, other)):
            for head, expected in ((0, initial), (1, updated), (2, updated)):
                branch = 'at-' + str(head)
                db.fork(branch, head)
                snapshot = store.load(branch)
                for key in ('state', 'execution', 'meta', 'artifact'):
                    self.assertEqual(snapshot[key], expected[key])
        timeline.move(self.db, 1)
        timeline.move(self.db, 0)
        self.assertEqual(self.store.load('main')['state'], initial['state'])
        self.assertEqual(other.load('main')['state'], updated['state'])

    def test_play_rollback_in_caller_transaction(self):
        self.start()
        root = self.store.load('main')
        self.db.begin(write=True)
        timeline.mark(self.db, 'keep', 0, branch=False)
        before = self.db.info()
        with self.assertRaisesRegex(RuntimeError, 'abort'):
            self.play('abort', publish=lambda finish: self.abort())
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.db.receipt('abort'))
        self.play('ok')
        self.db.rollback()
        self.assertEqual(self.store.load('main'), root)
        self.assertEqual(self.db.info()['tags'], {})
        self.assertIsNone(self.db.receipt('ok'))

    @staticmethod
    def abort():
        raise RuntimeError('abort')

    def test_binding_cannot_rewrite_existing_node_or_publish_twice(self):
        self.start()
        self.play('one')
        before, private = self.db.info(), self.private(1)
        with self.assertRaises(PermissionError):
            ProgramStore(self.path)
        with self.assertRaises(ValueError):
            timeline.append(self.db, self.db.read(1))
        finish = self.play('two', publish=lambda publish: publish)
        self.assertEqual(self.db.info(), before)
        self.db.begin(write=True)
        with self.assertRaises(Conflict), self.db:
            finish()
            finish()
        self.assertEqual(self.db.info(), before)
        self.assertEqual(self.private(1), private)
        self.assertIsNone(self.db.receipt('two'))


class NativeTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'program.db'
        self.store = self.enterContext(closing(ProgramStore(self.path)))

    def start(self):
        return self.store.create('main', 'a' * 64, {'s': {'secret': PRIVATE}}, {}, {})

    def play(self, revision, branch='main'):
        return self.store.publish(branch, revision, {'s': {'secret': PRIVATE, 'value': revision + 1}},
                                  {'pending': [PRIVATE]}, {'event': branch})

    def test_start_failure_and_retry(self):
        with self.assertRaisesRegex(RuntimeError, 'abort'), self.store.transaction():
            self.assertEqual(self.start()['head'], 0)
            raise RuntimeError('abort')
        self.assertFalse(self.store.in_transaction)
        with self.assertRaises(ValueError):
            self.store.info()
        self.assertEqual(self.start()['head'], 0)
        with self.assertRaises(Conflict):
            self.start()
        self.assertEqual(self.store.history('main'), [0])

    def test_changed_scopes_and_generation_validation_are_atomic(self):
        meta = dict(scopes=[dict(id='s', gen=1)])
        start = self.store.create('main', 'plan', {'s': {'n': 1}, 'other': {}}, {}, meta)
        start['state']['s']['n'] = -1
        self.assertEqual(self.store.load('main')['state']['s'], {'n': 1})
        next_meta = dict(scopes=[dict(id='s', gen=2)])
        with self.assertRaisesRegex(ValueError, 'generation'):
            self.store.publish('main', 0, {}, {}, next_meta, changed=[])
        self.assertEqual(self.store.info()['next'], 1)
        updated = self.store.publish('main', 0, {'s': {'n': 1}, 'other': object()}, {}, next_meta, changed={'s'})
        self.assertEqual(updated['scope_roots'], start['scope_roots'])
        self.assertNotEqual(updated['scope_map_root'], start['scope_map_root'])
        deleted = self.store.publish('main', 1, {}, {}, {}, changed=['s'])
        self.assertEqual(deleted['state'], {'other': {}})
        self.assertEqual(self.store.publish('main', 2, {}, {}, {})['state'], {})
        self.assertEqual(self.store.load('main', head=1)['meta'], next_meta)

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
        rt = PersistentRuntime.create(ir, lambda: access, self.store, contracts=contracts)
        host = Mock()
        with self.assertRaisesRegex(RuntimeError, 'transaction'), self.store.transaction():
            rt.commit(commands, expected_revision=0, host=host)
        host.infer.assert_not_called()
        host.infer_batch.assert_not_called()
        self.assertEqual(rt.head, 0)
        with self.store.transaction():
            rt.commit(commands, expected_revision=0, defer=True)
            rt.fork('side', expected_revision=1)
            rt.rewind(0, expected_revision=1)
        self.assertFalse(self.store.load('main')['execution']['pending'])
        self.assertTrue(self.store.load('side')['execution']['pending'])

    def test_fork_from_delta_rewind_and_replay(self):
        self.start()
        self.play(0)
        side = self.store.fork('main', 'side', 1, activate=True)
        self.assertEqual(side['head'], 1)
        self.assertEqual(self.store.info()['active'], 'side')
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
        archived = self.store.load('main', head=two['head'])
        self.assertEqual(archived['state'], two['state'])
        self.assertEqual((archived['delivery_revision'], archived['revision']), (-1, -1))
        with self.assertRaises(Conflict):
            self.play(1)
        self.assertEqual(self.store.rewind('main', 0, 3)['head'], 0)

    def test_mark_and_move_rollback_including_promotion_and_checkout(self):
        self.start()
        self.play(0)
        before = self.store.info()
        for action in (lambda: self.store.fork('main', 'side', 1, activate=True),
                       lambda: self.store.rewind('main', 0, 1)):
            with self.assertRaisesRegex(RuntimeError, 'abort'), self.store.transaction():
                action()
                self.assertNotEqual(self.store.info(), before)
                raise RuntimeError('abort')
            self.assertEqual(self.store.info(), before)

    def test_stale_writer_rejected_before_play(self):
        self.start()
        other = self.enterContext(closing(ProgramStore(self.path)))
        revision = other.load('main')['revision']
        self.play(0)
        with self.assertRaises(Conflict):
            other.publish('main', revision, {}, {}, {})
        self.assertEqual(self.store.history('main'), [1, 0])
        self.store.rewind('main', 0, 1)
        with self.assertRaises(Conflict):
            self.play(1)
        self.assertEqual(other.history('main'), [0])
