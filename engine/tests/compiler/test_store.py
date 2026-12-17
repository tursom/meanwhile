"""A bound program, its story and its receipt share one native publication."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier, RLock
import unittest

from meanwhile_native import ConflictError
from native_db import NativeDB
import native_scopes as scopes
from native_story import Story
from runtime import Access, Conflict
from runtime.host import Admission, Contract as Prompt, Host, LocalProvider, Narrator
from runtime.store import TimelineStore, turn_policy
from runtime.tasks import Contract
import state
from story_server.turn_binding import TurnBinding
import timeline
from .test_compilation import approve, bindings, compile_fixture, fixture
from .test_host import CAPS
from .test_persistent import answer, reduce_record


class BoundStoryTest(unittest.TestCase):
    """Offline deployment. Only the local provider supplies semantic answers."""

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'bound.mw'
        self.db = self.enterContext(closing(NativeDB(self.path, 'rwc')))
        self.calls = []
        self.allowed = True
        self.bad_answer = False

    def generate(self, request):
        self.assertFalse(self.db.in_transaction)
        data = json.loads(request.input_json)
        self.calls.append(data)
        if self.bad_answer:
            return '{}'
        return json.dumps(answer(dict(payload=data), 'private-assessment'))

    def start(self, name='reports', *, plan=None, project=None, initial=None):
        source, packages = fixture(name)
        ir, report = compile_fixture(source, packages)
        meta = ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        routes = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        self.access = Access(approve(ir), refs, refs, routes)
        provider = LocalProvider(self.generate)
        narrator = Narrator(lambda *_: Admission({}, authorized=True, accepts_priors=True),
                            list, provider, lambda: True)
        levels = {t['contract_ref']: t['execution'] for bp in ir['scope_blueprints'].values()
                  for t in bp['semantic_tasks']}
        prompts = {ref: Prompt(levels[slot], 'Observe.') for ref, slot in report['contracts'].items()}
        host = Host(attest=lambda: replace(CAPS, max_timeout_ms=15000), provider=provider,
                    narrator=narrator, contracts=prompts)
        turn = TurnBinding.assemble(source, packages, bindings=bindings(source), authority=lambda: self.access,
            host=host, policies={ref: Contract(ref, reduce_record) for ref in prompts}, ref=name + '/1',
            plan=plan or self.plan, project=project or self.project,
            render=lambda intent, facts: facts['text'], validate=lambda intent, facts, text: text == facts['text'])
        self.db.binding = scopes.Binding('compiler-test', turn, lambda sid: self.allowed, RLock())
        self.save_id = turn.start(self.db, state.initial(seed=1), initial=initial)
        self.binding = self.db.binding
        self.opening = self.db.info()
        self.base = self.opening['branches']['main']
        self.store = TimelineStore(self.db)

    @staticmethod
    def plan(actor, intent, evidence):
        priority = 60 if intent['input'] == 'urgent' else 40
        commands = [dict(scope='s2', op='assign', fields={'f0': 1, 'f1': priority})]
        if intent['input'] == 'assess':
            commands.append(dict(scope='s2', op='invoke', rule='r0'))
        return commands

    @staticmethod
    def project(read):
        read('s0')  # Read-only dependency, including on replay.
        hq = read('s2')
        return dict(text='Assessed.' if hq.get('interpretations') else 'Filed.')

    def private(self, node):
        return self.db._call('read', node=node, section='private')

    def play(self, request_id, text='file', *, branch='main', expected=None, **options):
        if expected is None:
            expected = self.db.info()['branches'][branch]
        return self.db.play(dict(input=text, minutes=1), branch=branch, expected=expected,
                            request_id=request_id, **options)


class ScopeSharingTest(BoundStoryTest):
    def test_small_write_preserves_large_scope_and_equivalent_turns_share_root(self):
        reports = {f'r{i}': dict(n=i, fields={'b': 2, 'a': 1}) for i in range(500)}
        self.start(initial={'s0': dict(selections={'f3': reports})})
        side = self.db.fork('side', 0)['branches']['side']
        first = self.play('first')['result']
        second = self.db.play(dict(minutes=1, input='file'), branch='side', expected=side,
                              request_id='second')['result']
        self.assertNotEqual(first['node'], second['node'])
        left = timeline.reader(self.db, first['node'])
        right = timeline.reader(self.db, second['node'])
        self.assertEqual(left.root, right.root)
        self.assertNotEqual(left.root, timeline.reader(self.db, 0).root)
        self.assertEqual(left.get(scopes.CONTENT + 's0')[1]['selections']['f3'], reports)
        self.assertEqual(left.get(scopes.META)['receipt']['writes'], ['s2'])


class StoreTest(BoundStoryTest):
    def setUp(self):
        super().setUp()
        self.start()

    def test_opening_and_turn_share_nodes_without_mutable_aliases(self):
        first = self.store.load('main')
        view = timeline.reader(self.db, 0)
        self.assertEqual(first['artifact'], self.binding.turn.ir['artifact_digest'])
        self.assertEqual(turn_policy(view), self.binding.turn.key)
        self.assertEqual(first['meta']['bindings'], dict(self.binding.check(self.save_id), story=view.hot['story_id']))
        for scope in first['meta']['scopes']:
            sid = scope['id']
            self.assertEqual(view.get(scopes.CONTENT + sid), [scope['gen'], first['state'][sid]])
        detached = self.store.load('main')
        detached['state']['s2']['fields']['f1'] = 99
        detached['execution']['pending'].append('bad')
        detached['meta']['scopes'].clear()
        self.assertEqual(self.store.load('main'), first)

        receipt = self.play('first')['result']
        self.assertEqual(self.db.receipt('first'), receipt)
        self.assertEqual(list(timeline.nodes(self.db)), [(0, None, 0), (1, 0, 1)])
        snap = self.store.load('main', head=receipt['node'])
        self.assertEqual((snap['head'], snap['revision']), (1, receipt['revision']))
        self.assertEqual(self.db.read(1, 'turn', 'narration'), 'Filed.')
        self.assertEqual(snap['state']['s2']['fields']['f1'], 40)
        self.assertEqual(snap['execution'], first['execution'])
        self.assertEqual(snap['meta']['receipt']['writes'], ['s2'])
        self.assertNotEqual(timeline.reader(self.db, 1).root, view.root)
        self.assertEqual(timeline.reader(self.db, 0).root, view.root)
        for sid in ('s0', 's1'):
            self.assertEqual(snap['state'][sid], first['state'][sid])

    def test_fork_undo_history_and_aba(self):
        self.play('first', 'assess')
        before = self.db.info()['branches']['main']
        shared = self.private(1)
        side = self.db.fork('side', 1)['branches']['side']
        self.assertEqual(side, dict(head=1, revision=0))
        self.assertEqual(self.db.info()['next'], 2)
        self.assertEqual(self.store.load('side')['execution'], shared[scopes.EXEC])
        result = self.play('second', 'urgent')['result']
        archived = self.private(2)
        self.assertEqual(self.store.load('side')['state']['s2']['fields']['f1'], 40)
        with self.assertRaises(Conflict):
            self.store.load('side', head=2)
        current = self.db.info()['branches']['main']
        restored = self.db.undo('main', current)['branches']['main']
        self.assertEqual(restored, dict(head=1, revision=3))
        self.assertEqual(self.private(restored['head']), shared)
        with self.assertRaises(ConflictError):
            self.play('aba', expected=before)
        with self.assertRaises(ConflictError):
            self.db.undo('main', before)
        self.assertIsNone(self.db.receipt('aba'))
        self.assertEqual(self.play('second', 'urgent', expected=before), dict(replayed=True, result=result))
        self.assertEqual(self.db.info()['branches']['main'], restored)
        again = self.play('again', 'urgent')['result']
        self.assertEqual((again['node'], again['revision']), (3, 4))
        self.assertEqual(self.private(2), archived)
        self.assertEqual(self.private(3)[scopes.CONTENT + 's2'], archived[scopes.CONTENT + 's2'])
        self.play('child', 'assess', branch='side')
        self.assertEqual(list(timeline.ancestors(self.db, 4)), [(4, 2), (1, 1), (0, 0)])
        self.assertEqual(list(timeline.ancestors(self.db, 3)), [(3, 2), (1, 1), (0, 0)])
        self.assertEqual(len(self.store.load('side')['execution']['resolved']), 2)
        self.assertEqual(self.store.load('main')['execution'], shared[scopes.EXEC])

    def test_outer_rollback_discards_story_scope_receipt_and_fork(self):
        opening = self.private(0)
        self.db.begin(write=True)
        staged = self.play('atomic')['result']
        self.db.fork('temp', 1)
        self.db.undo('main', self.db.info()['branches']['main'])
        self.assertEqual(self.db.receipt('atomic'), staged)
        self.assertEqual(self.store.load('temp')['state']['s2']['fields']['f1'], 40)
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.db.info(), self.opening)
        self.assertEqual(self.private(0), opening)
        self.assertIsNone(self.db.receipt('atomic'))
        with self.assertRaises(ValueError):
            self.private(1)
        with self.db:
            self.db.begin(write=True)
            self.db.fork('keep', 0)
            with self.assertRaises(ConflictError):
                self.db.fork('keep', 0)
            retry = self.play('atomic')
            self.assertTrue(retry['published'])
            self.assertEqual(retry['result'], staged)
        with closing(Story(self.path, binding=self.binding)) as peer:
            self.assertEqual(peer.info()['branches']['keep']['head'], 0)
            self.assertEqual(TimelineStore(peer).load('main'), self.store.load('main'))

    def test_duplicate_start_and_invalid_intents_leave_no_node_or_receipt(self):
        original = self.private(0)
        with self.assertRaises(ConflictError):
            self.db.start(seed=2)
        for extra in (dict(minutes=True), dict(minutes=-1), dict(commands=[]), dict(narration='bypass'),
                      dict(scope='s2'), dict(proposal={}), dict(actions=[float('nan')])):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.db.play(dict(input='assess', **extra), branch='main', expected=self.base, request_id='invalid')
        self.assertFalse(self.calls)
        self.assertEqual(self.db.info(), self.opening)
        self.assertEqual(self.private(0), original)
        self.assertIsNone(self.db.receipt('invalid'))

    def test_binding_cannot_be_bypassed_by_management_or_raw_edits(self):
        original = self.private(0)
        with closing(Story(self.path)) as unbound:
            with self.assertRaisesRegex(ValueError, 'dedicated execution host'):
                timeline.append(unbound, unbound.read(0))
            raw = dict(branch='main', expected=self.base, request_id='raw',
                       edits=[dict(op='delete_private', path=[scopes.META])], result={})
            with self.assertRaisesRegex(ValueError, 'validated candidate'):
                unbound._call('commit', turn=raw)
        self.assertEqual(self.db.info(), self.opening)
        self.assertEqual(self.private(0), original)
        self.assertIsNone(self.db.receipt('raw'))

    def test_corrupt_private_frames_fail_replay_authorization(self):
        self.play('file')
        key = scopes.CONTENT + 's2'
        for edit, error in [({scopes.ARTIFACT: 'wrong'}, PermissionError),
                            ({scopes.EXEC: {}}, ValueError),
                            ({scopes.META: {}}, PermissionError),
                            ({key: [999, {}]}, PermissionError),
                            ({scopes.CONTENT + 'unknown': [1, {}]}, PermissionError)]:
            with self.subTest(edit=edit), self.assertRaises(error):
                with scopes.replay_guard(self.binding, self.private(1) | edit, save_id=self.save_id):
                    self.fail('accepted damaged scope records')
        missing = self.private(1)
        del missing[key]
        with self.assertRaises(PermissionError), scopes.replay_guard(self.binding, missing, save_id=self.save_id):
            self.fail('accepted missing scope')
        self.assertTrue(self.play('file', expected=self.base)['replayed'])

    def test_copy_has_no_authority_to_resume_original_program(self):
        self.play('original')
        with closing(NativeDB(self.path.with_name('copy.mw'), 'rwc')) as copy:
            timeline.export(self.db, copy, 1)
            copy.binding = self.binding
            info = copy.info()
            self.assertNotEqual(info['save_id'], self.save_id)
            self.assertIsNone(copy.receipt('original'))
            with self.assertRaises(PermissionError):
                timeline.play(copy, dict(input='assess'))
            self.assertEqual(copy.info(), info)
            self.assertFalse(self.calls)

    def test_cold_read_only_reopen(self):
        receipt = self.play('cold', 'assess')['result']
        expected = self.store.load('main')
        self.db.close()
        with closing(NativeDB(self.path, 'ro')) as db:
            db.binding = self.binding
            self.assertEqual(db.info()['save_id'], self.save_id)
            self.assertEqual(TimelineStore(db).load('main'), expected)
            self.assertEqual(db.play(dict(input='assess', minutes=1), branch='main', expected=self.base,
                                     request_id='cold'), dict(replayed=True, result=receipt))
            self.assertFalse(timeline.reader(db, 0).get(scopes.EXEC)['resolved'])
            with self.assertRaisesRegex(ValueError, 'read-only'):
                timeline.play(db, dict(input='file'))
            self.assertEqual(TimelineStore(db).load('main'), expected)
        self.assertEqual(len(self.calls), 1)

    def test_damaged_head_blocks_reads_publication_and_receipt_replay(self):
        self.play('first')
        self.store.load('main')
        # Fault injection only, against this test's synthetic native slot.
        with closing(sqlite3.connect(self.path)) as raw, raw:
            key = b'N' + (1).to_bytes(8, 'big')
            self.assertEqual(raw.execute('UPDATE records SET v=? WHERE k=?', (b'broken', key)).rowcount, 1)
        for operation in (lambda: self.store.load('main'), lambda: self.db.read(1),
                          lambda: self.play('first', expected=self.base), lambda: self.play('next')):
            with self.assertRaises(ValueError):
                operation()
        self.assertEqual(self.db.info()['next'], 2)
        self.assertIsNone(self.db.receipt('next'))

    def test_missing_parent_blocks_history_and_lineage_copy(self):
        self.play('first')
        with closing(sqlite3.connect(self.path)) as raw, raw:
            key = b'N' + (0).to_bytes(8, 'big')
            self.assertEqual(raw.execute('DELETE FROM records WHERE k=?', (key,)).rowcount, 1)
        self.assertEqual(self.store.load('main')['head'], 1)
        with self.assertRaises(ValueError):
            list(timeline.history(self.db, 1, 2))
        with closing(NativeDB(self.path.with_name('broken.mw'), 'rwc')) as dest:
            with self.assertRaises(ValueError):
                timeline.export(self.db, dest, 1)
            self.assertEqual(dest.start(seed=1)['next'], 1)

    def test_stale_prepared_turn_does_not_overwrite_winner(self):
        def race(finish):
            with closing(Story(self.path, binding=self.binding)) as peer:
                peer.play(dict(input='urgent'), branch='main', expected=self.base, request_id='winner')
            return finish()

        with self.assertRaises(ConflictError):
            self.play('stale', 'assess', publish=race)
        self.assertIsNone(self.db.receipt('stale'))
        self.assertEqual(self.db.read(1, 'turn', 'input'), 'urgent')
        self.assertEqual(self.store.load('main')['state']['s2']['fields']['f1'], 60)
        self.assertFalse(self.private(1)[scopes.EXEC]['resolved'])
        self.assertEqual(len(self.calls), 1)

    def test_two_connections_one_publication(self):
        ready = Barrier(2, timeout=10)

        def publish(finish):
            ready.wait()
            return finish()

        def attempt(text):
            with closing(Story(self.path, binding=self.binding)) as peer:
                try:
                    return peer.play(dict(input=text), branch='main', expected=self.base,
                                     request_id=text, publish=publish)['result']
                except ConflictError:
                    return None

        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(attempt, ('file', 'urgent')))
        winner, = [r for r in results if r is not None]
        self.assertEqual(list(timeline.nodes(self.db)), [(0, None, 0), (1, 0, 1)])
        text = self.db.read(1, 'turn', 'input')
        self.assertEqual(self.db.receipt(text), winner)
        self.assertIsNone(self.db.receipt('file' if text == 'urgent' else 'urgent'))
        self.assertEqual(self.store.load('main')['state']['s2']['fields']['f1'], 60 if text == 'urgent' else 40)
