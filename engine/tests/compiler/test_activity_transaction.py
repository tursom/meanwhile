"""D8: one bound story node for speech, retention and an activity graph."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from domains import experience, recognition, retained, speech
from meanwhile_native import ConflictError
from native_db import NativeDB
from native_scopes import Binding, CONTENT, replay_guard
import native_simulation
from runtime import game
from runtime.persistent import PersistentRuntime
from runtime.store import TimelineStore
import state
from story_server.turn_binding import TurnBinding
from test_local_matters import promise
from test_recognition import say
import timeline

from .test_activity_lifecycle import ActivityGraph
from .test_decision_evidence import MARKS, OFFER, OWN, request_mark
from .test_decision_order import REQUESTS
from .test_decision_window import CODE
from .test_intention_binding import WHO


class TransactionTest(ActivityGraph, unittest.TestCase):
    """Fixed pair of spoken references, not /6 matter annotations or a handoff."""

    def setUp(self):
        initial = self.compile_activity()
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'bound.db'
        self.plan_calls = 0
        binding = TurnBinding('activity/1', self.ir, lambda: self.access, None, {}, self.plan, self.project,
                              lambda intent, facts, text: facts['scope'] == self.target and bool(text),
                              lambda intent, scope: '街边。')
        self.binding = Binding('activity', binding, initial=initial)
        self.connect()
        self.db.start_facts(state.initial(seed=19), local_matters=True)
        self.post(*(promise(i, words=OFFER.format(m)) for i, m in enumerate(MARKS)))
        for size in (32, 32, 32, 30):
            self.post(*(say(i) for i in range(size)))

    def connect(self):
        self.db = NativeDB(self.path, 'rw' if self.path.exists() else 'rwc')
        self.addCleanup(self.db.close)
        self.db.binding = self.binding

    def reader(self, branch='main'):
        return timeline.local_reader(self.db, self.db.info()['branches'][branch]['head'])

    def ready(self, branch='main'):
        self.rt = PersistentRuntime.open(self.ir, lambda: self.access, TimelineStore(self.db), branch)
        return self.responds(1)

    def project(self, read):
        view = read(self.target)
        self.planned = deepcopy(view['fields'])
        return dict(scope=view['scope'])

    def plan(self, actor, intent, outcomes):
        # All actions are simultaneous-minute speech. Native still owns admission.
        self.plan_calls += 1
        self.assertEqual(intent['minutes'], 0)
        self.assertEqual(actor, 'tursom')
        root = self.root
        peer = recognition.marks(self.parent.full(), WHO)[actor]
        proxy = (self.parent.get(root + 'recognition/visual/1') or {}).get(peer)
        local = retained.local(self.parent, root)
        self.start_seq = self.parent.get(root + 'observations/next') or 0
        turn = self.parent.hot['tracking']['turn'] + 1
        policy = self.parent.get(retained.POLICY)
        codes = []
        # The first two accounts in this fixture are the two self utterances.
        for i in (0, 1):
            if local['active'].get(str(i), {}).get('detail'):
                row = self.parent.get(root + f'observations/rows/{i:020}')
                row = retained.available(row, local['active'], automatic=True, turn=turn, minute=0)
                item = retained.project(row, layered=True, turn=turn, minute=0)
                if (item['fidelity'] == 'verbatim' and row['precision'] == 'self'
                        and proxy is not None and row['cues']['visual/1'] == proxy):
                    codes.append(CODE.get(OWN.get(item['summary'])))
        commands = []
        self.expected_rows = {}
        self.before_samples = {}
        for ordinal, outcome in enumerate(outcomes):
            self.assertEqual((outcome['type'], outcome['at']), (speech.LOCAL, 0))
            sample = self.samples[outcome['id']].get(WHO)
            if sample is None:
                continue
            seq = self.start_seq + len(self.expected_rows)
            row = experience.encode_speech(WHO, sample, seq, turn)
            self.expected_rows[ordinal] = (row, sample.get('visual_mark'))
            cue = 0
            if sample['precision'] == 'clear' and sample.get('visual_mark') == peer:
                cue = CODE.get(REQUESTS.get(sample['words']), 3)
            precision = tuple(local['active'].get(k, {}).get('detail', False) for k in ('0', '1'))
            self.before_samples[ordinal] = precision
            complete = len(codes) == 2 and all(codes) and all(precision)
            commands.extend(self.frame_for(seq + 1, cue, match=complete and codes.count(cue) == 1))
            # Forecast detail competition only. New topic buckets and day counts
            # are irrelevant to precision in this frozen, zero-minute fixture.
            local['active'][str(seq)] = dict(detail=True, topics={}, **{k: row[k] for k in (
                'minute', 'turn', 'last_strengthened', 'base', 'stability')})
            local = experience._native('retained_projection', local=local, policy=policy, turn=turn, minute=0)
        self.details = {k for k, v in local['active'].items() if v['detail']}
        return commands

    def verify_prefixes(self, view, accepted):
        # Independent oracle ONLY for this fixture: all prior receipts are fresh,
        # equal-strength, unreinforced, minute-zero speech. Newer sequence wins ties.
        capacity = view.get(retained.POLICY)['details']
        for ordinal, seq in accepted.items():
            expected = tuple(max(0, seq - capacity) <= i < seq for i in (0, 1))
            if self.before_samples[ordinal] != expected:
                raise ValueError('pre-reception precision mismatch')

    def verify(self, view, node):
        root = self.root
        self.assertEqual(game._root(view.hot, WHO), root)
        if view.get(root + 'observations/next') != self.start_seq + len(self.expected_rows):
            raise ValueError('reception count mismatch')
        generation = view.hot['generations']['character:' + WHO]
        proxies = view.get(root + 'recognition/visual/1') or {}
        accepted = {}
        for ordinal, (expected, feature) in self.expected_rows.items():
            origin = json.dumps(dict(node=node, ordinal=ordinal, save_id=self.save_id), separators=(',', ':'))
            seq = view.get(f'@scope/ingress/{WHO}/{generation}/{origin}')
            if seq != expected['seq']:
                raise ValueError('reception identity mismatch')
            accepted[ordinal] = seq
            row = view.get(root + f'observations/rows/{seq:020}')
            if (any(row.get(k) != v for k, v in expected.items()) or (feature is not None and feature not in proxies)
                    or row.get('cues', {}).get('visual/1') != proxies.get(feature)):
                raise ValueError('reception content mismatch')
        actual = retained.local(view, root)['active']
        if self.details != {k for k, v in actual.items() if v['detail']}:
            raise ValueError('retention mismatch')
        if view.get(CONTENT + self.target)[1]['fields'] != self.planned:
            raise ValueError('activity mismatch')
        self.verify_prefixes(view, accepted)

    def post(self, *actions, branch='main', request=None, expected=None, preview=False, before_commit=None):
        # Test-only tap of the actual delivery map passed to the journal. No
        # second execution of an action, no lookup by speaker's draft text.
        settle = native_simulation.settle

        def sample(*args, **kwargs):
            result = settle(*args, **kwargs)
            self.samples = deepcopy(result[0].observations)
            return result

        self.db.begin(write=True)
        try:
            info = self.db.info()
            self.save_id = info['save_id']
            position = expected or info['branches'][branch]
            self.parent = timeline.local_reader(self.db, position['head'])
            self.root = game._root(self.parent.hot, WHO)
            with patch.object(native_simulation, 'settle', side_effect=sample) as calls:
                result = self.db.play(dict(input='听', minutes=0, actions=list(actions)), branch=branch,
                                      expected=position, request_id=request or f"story{info['next']}")
            self.assertEqual(calls.call_count, 0 if result['replayed'] else 1)
            node = result['result']['node']
            if not result['replayed']:
                self.verify(timeline.local_reader(self.db, node), node)
            if before_commit:
                before_commit()
            private = self.db._call('read', node=node, section='private')
            with replay_guard(self.binding, private, save_id=self.save_id):
                if preview:
                    self.db.rollback()
                else:
                    self.db.commit()
            return result['result']
        finally:
            self.db.rollback()

    def test_one_node_preview_retry_reopen_and_undo(self):
        before = self.db.info()
        pos = before['branches']['main']
        red = request_mark('红线')
        trial = self.post(red, request='red', preview=True)
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.db.receipt('red'))
        self.assertFalse(self.ready())
        result = self.post(red, request='red')
        self.assertEqual(result, trial)
        after = self.db.info()
        self.assertEqual(after['next'], before['next'] + 1)
        self.assertEqual(self.post(red, request='red', expected=pos), result)
        self.assertEqual(self.db.info(), after)
        self.db.close()
        self.connect()
        self.assertTrue(self.ready())
        view = self.reader()
        self.assertFalse(retained.local(view, self.root)['active']['0']['detail'])
        self.assertIn('红线', view.memories(WHO, 1)[0]['summary'])
        self.db.undo('main', after['branches']['main'])
        self.assertFalse(self.ready())
        self.assertTrue(retained.local(self.reader(), self.root)['active']['0']['detail'])

    def test_receipt_order_in_one_commit_matches_split_branches(self):
        base = self.db.info()['branches']['main']['head']
        for branch in ('split', 'early'):
            self.db.fork(branch, base)
        red = request_mark('红线', 1)
        self.post(say(0), red)
        self.post(say(0), branch='split')
        self.post(red, branch='split')
        self.post(red, say(0), branch='early')
        self.assertFalse(self.ready())
        self.assertFalse(self.ready('split'))
        self.assertTrue(self.ready('early'))
        self.assertEqual(self.reader().get(CONTENT + self.target), self.reader('split').get(CONTENT + self.target))
        for branch in ('main', 'split', 'early'):
            self.assertEqual(self.reader(branch).get(self.root + 'observations/next'), 130)

    def test_fault_in_either_output_aborts_the_whole_node(self):
        before = self.db.info()
        baseline = self.reader().root
        settle = self.db._settle

        def corrupt(candidate, raw, preview):
            proposed = json.loads(raw)
            deliveries = proposed['journal']['deliveries']
            if fault == 'remove':
                deliveries[0]['audience'].pop(WHO)
            elif fault == 'change':
                deliveries[0]['audience'][WHO]['words'] = '另一个记号。'
            elif fault == 'reverse':
                deliveries.reverse()
            else:
                fields = proposed['private'][CONTENT + self.target][1]['fields']
                fields[self.slots['selected']] = 0
            return settle(candidate, json.dumps(proposed), preview)

        for fault, reason in [('remove', 'reception count'), ('change', 'reception content'),
                              ('reverse', 'reception identity'), ('graph', 'activity mismatch')]:
            with self.subTest(fault=fault), patch.object(self.db, '_settle', corrupt):
                with self.assertRaisesRegex(ValueError, reason):
                    self.post(request_mark('红线'), say(1), request='fault')
                self.assertEqual(self.db.info(), before)
                self.assertEqual(self.reader().root, baseline)
                self.assertIsNone(self.db.receipt('fault'))
                self.assertFalse(self.ready())

    def test_revoke_after_staging_and_again_on_replay(self):
        before = self.db.info()
        position = before['branches']['main']
        access = self.access
        red = request_mark('红线')

        def revoke():
            self.assertTrue(self.ready())
            self.access = replace(access, routes=frozenset())

        with self.assertRaises(PermissionError):
            self.post(red, request='guarded', before_commit=revoke)
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.db.receipt('guarded'))
        self.access = access
        self.assertFalse(self.ready())
        self.post(red, request='guarded')
        after = self.db.info()
        revoke()
        with self.assertRaises(PermissionError):
            self.post(red, request='guarded', expected=position)
        self.assertEqual(self.db.info(), after)

    def test_conflicting_retry_and_stale_branch_do_not_recompute(self):
        position = self.db.info()['branches']['main']
        self.post(request_mark('红线'), request='first')
        after = self.db.info()
        planned = self.plan_calls
        for request in ('first', 'stale'):
            with self.assertRaises(ConflictError):
                self.post(request_mark('蓝线'), request=request, expected=position)
        self.assertEqual(self.plan_calls, planned)
        self.assertEqual(self.db.info(), after)
        self.assertTrue(self.ready())

    def test_final_precision_does_not_certify_an_intermediate_sample(self):
        # Counterexample: delay just the first eviction in the host's forecast.
        # Native settlement still has the same receipts and final detail set.
        self.db.fork('fault', self.db.info()['branches']['main']['head'])
        actions = (say(0), request_mark('红线', 1))
        self.post(*actions)
        native = experience._native

        def late_trim(op, **kwargs):
            result = native(op, **kwargs)
            if op == 'retained_projection' and set(result['active']) == set(map(str, range(129))):
                self.assertFalse(result['active']['0']['detail'])
                result['active']['0']['detail'] = True
            return result

        verify = self.verify_prefixes

        def inspect_staged(view, accepted):
            self.assertEqual(retained.local(self.reader(), self.root), retained.local(view, self.root))
            self.assertFalse(self.ready())
            self.assertTrue(self.ready('fault'))
            verify(view, accepted)

        before = self.db.info()
        with patch.object(experience, '_native', side_effect=late_trim), \
                patch.object(self, 'verify_prefixes', side_effect=inspect_staged), \
                self.assertRaisesRegex(ValueError, 'pre-reception precision mismatch'):
            self.post(*actions, branch='fault', request='late')
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.db.receipt('late'))
        self.assertFalse(self.ready('fault'))
