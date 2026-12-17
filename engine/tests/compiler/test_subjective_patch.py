"""Phase 2: one real speech, a mistaken attribution, and isolated Native snapshots."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from domains import retained
from native_db import NativeDB
from runtime import host, tasks
from runtime.phenomenal import CONTRACT
from runtime.subjective_patch import SubjectivePatchApplier, audit_key, root
import state
from test_native_facts import say
from test_recall_pages import turn
import timeline

from .test_host import CAPS


THOUGHT = '他早就知道那封信的下落，故意隐瞒了。'
PLAN = '下次亲自核实。'
PREFIX = root('anna', 1)


def encode(text):
    # A trusted, deterministic vector fixture. No model or network.
    return [int('隐瞒' in text or text == '遮掩'), int('核实' in text), int('保密' in text)]


def answer(request):
    heard, = json.loads(request.input_json)['new_perceptions']
    assert heard['words'] == '我没有见过那封信。'
    return json.dumps(dict(operations=dict(create=[
        dict(ref='$a', kind='subjective.Thought', content=THOUGHT, cues=['信的下落'],
             grounded_in_perception=heard['ref']['handle']),
        dict(ref='$b', kind='subjective.Intention', content=PLAN)],
        connect=[{'from': '$a', 'relation': 'attributed_to', 'to': heard['about']['handle']},
                 {'from': '$b', 'relation': 'motivated_by', 'to': '$a'}]),
        wake_triggers=[dict(when='perception_related', target=heard['about']['handle'])]),
        ensure_ascii=False, separators=(',', ':'))


class SubjectiveTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'trial.sqlite'
        self.epoch = 'grant-1'
        self.clock = 0
        self.connect('rwc')
        timeline.start(self.db, state.initial(seed=19), layered_recall=True)
        self.api.enable('main', 'anna')
        self.api.enable('main', 'tursom')
        self.baseline = timeline.play(self.db, turn(say(words='我没有见过那封信。')))
        self.db.fork('side', self.baseline)
        self.envelope, self.sandbox = self.api.open('main', 'anna')
        self.token = self.sandbox.registry.token
        self.host = host.Host(attest=lambda: CAPS, provider=host.LocalProvider(answer),
                              contracts={CONTRACT: host.Contract('isolated', 'Report a local proposal.')})
        self.patch = self.host.infer(self.envelope)

    def connect(self, mode='rw'):
        self.db = NativeDB(self.path, mode)
        self.addCleanup(self.db.close)
        self.api = SubjectivePatchApplier(self.db, grant=lambda who, gen: self.epoch, encode=encode,
                                          deliveries=tasks.Deliveries(ttl=4, clock=lambda: self.clock))

    def private(self, key='graph', branch='main'):
        head = self.db.info()['branches'][branch]['head']
        path = audit_key('anna', 1) if key == 'audit' else PREFIX + key
        return self.db._call('read', node=head, section='private', path=[path])

    def commit(self):
        return self.api.submit('main', self.token, self.patch)

    def reject(self, patch):
        before = self.db.info()
        with self.assertRaises((tasks.BadProposal, PermissionError)):
            self.api.submit('main', self.token, patch)
        self.assertEqual(before, self.db.info())
        self.assertEqual(self.private()['nodes'], {})
        self.assertEqual(self.private('audit'), {})

    def test_false_belief_persists_with_private_evidence_and_isolated_branch(self):
        result = self.commit()
        self.assertEqual(result['node'], self.baseline + 1)
        self.assertEqual(self.db.read(result['node'], 'tracking'), self.db.read(self.baseline, 'tracking'))
        self.assertNotIn(THOUGHT, str(self.db.read(result['node'])))
        self.db.close()
        self.connect()
        self.assertEqual(self.commit(), result)
        self.assertEqual(self.private()['watermark'], 1)
        self.assertEqual(len(self.private()['wake_triggers']), 1)
        self.assertEqual(self.private('audit')['n0']['grounded_in']['observation'], 0)
        envelope, sandbox = self.api.open('main', 'anna')
        data = envelope['payload']
        self.assertFalse(data['new_perceptions'])
        thought, = data['associative_context']
        self.assertEqual(thought['text'], THOUGHT)
        self.assertEqual(data['pending_items'][0]['text'], PLAN)
        self.assertNotIn('grounded_in', str(data))
        for q in (thought['about'], {'cue': '信的下落'}, {'semantic': '遮掩'}):
            row, = sandbox.query_recall(q)['rows']
            self.assertEqual((row['ref'], row['text']), (thought['ref'], THOUGHT))
        for branch, actor in [('side', 'anna'), ('main', 'tursom')]:
            other, local = self.api.open(branch, actor)
            self.assertNotIn(THOUGHT, str(other))
            self.assertNotIn(PLAN, str(other))
            self.assertFalse(local.query_recall({'cue': '信的下落'})['rows'])

    def test_forged_source_or_wrong_type_is_atomic(self):
        other, _ = self.api.open('main', 'tursom')
        for value in ('invented', 0, other['payload']['new_perceptions'][0]['ref'],
                      self.envelope['payload']['new_perceptions'][0]['about']):
            patch = deepcopy(self.patch)
            patch['operations']['create'][1]['grounded_in_perception'] = value
            self.reject(patch)

    def test_cross_scope_hard_edges_and_unresolved_temps(self):
        other, _ = self.api.open('main', 'tursom')
        foreign = other['payload']['new_perceptions'][0]['ref']
        for relation, ref in [('grounded_in', '$a'), ('explains', foreign), ('explains', '$missing')]:
            patch = deepcopy(self.patch)
            patch['operations']['connect'].append({'from': '$b', 'relation': relation, 'to': ref})
            self.reject(patch)
        for ref in (foreign, 'n0', 'o0', self.envelope['payload']['new_perceptions'][0]['ref']):
            patch = deepcopy(self.patch)
            patch['operations']['revise'] = [dict(target=ref, content='forged')]
            self.reject(patch)
        patch = deepcopy(self.patch)
        patch['wake_triggers'][0]['target'] = foreign
        self.reject(patch)

    def test_consumption_revoke_rollback_and_redelivery(self):
        self.epoch = None
        self.reject(self.patch)
        self.epoch = 'grant-2'
        self.reject(self.patch)
        envelope, current = self.api.open('main', 'anna', retry=True)
        self.reject(self.patch)
        self.token = current.registry.token
        self.reject(self.patch)  # The previous handle namespace also expired.
        self.patch = self.host.infer(envelope)
        first = self.commit()
        self.assertEqual(self.commit(), first)
        self.assertEqual(self.db.info()['branches']['main']['head'], first['node'])
        with self.assertRaises(tasks.BadProposal):
            self.api.submit('main', self.token, {'operations': {}})
        with self.assertRaises(PermissionError):
            current.query_recall({'cue': '核实'})
        self.db.undo('main', self.db.info()['branches']['main'])
        self.reject(self.patch)

    def test_undo_back_to_same_snapshot_does_not_revive_live_lease(self):
        timeline.play(self.db, turn(minutes=0))
        self.db.undo('main', self.db.info()['branches']['main'])
        self.assertEqual(self.db.info()['branches']['main']['head'], self.baseline)
        self.reject(self.patch)

    def test_revision_gist_fade_and_no_traversal_through_placeholder(self):
        self.commit()
        original = self.private('audit')
        envelope, session = self.api.open('main', 'anna')
        ref = envelope['payload']['associative_context'][0]['ref']
        self.api.submit('main', session.registry.token, {'operations': {'revise': [
            dict(target=ref, content='应该保密。', cues=['保密'])]}})
        self.db.fork('vivid', self.db.info()['branches']['main']['head'])
        envelope, session = self.api.open('main', 'anna')
        for query in ({'cue': '信的下落'}, {'semantic': '遮掩'}):
            self.assertFalse(session.query_recall(query)['rows'])
        thought, = session.query_recall({'semantic': '保密'})['rows']
        self.api.submit('main', session.registry.token, dict(operations=dict(fade=[
            dict(target=thought['ref'], target_tier='gist')])))
        envelope, session = self.api.open('main', 'anna')
        self.assertNotIn('保密', str(envelope))
        self.assertNotIn('n0', self.private()['index']['vectors'])
        for query in ({'cue': '保密'}, {'semantic': '保密'}):
            self.assertFalse(session.query_recall(query)['rows'])
        intent = envelope['payload']['pending_items'][0]['ref']
        gist, = session.query_recall(intent)['rows']
        self.assertEqual(gist['fidelity'], 'gist')
        self.assertNotIn('保密', str(gist))
        self.assertFalse(session.query_recall(gist['ref'])['rows'])
        for change in (dict(revise=[dict(target=gist['ref'], content='原文')]),
                       dict(fade=[dict(target=gist['ref'], target_tier='vivid')])):
            with self.assertRaises(tasks.BadProposal):
                self.api.submit('main', session.registry.token, dict(operations=change))
        self.api.submit('main', session.registry.token, dict(operations=dict(fade=[
            dict(target=gist['ref'], target_tier='faded')])))
        self.assertEqual(self.private('audit'), original)
        envelope, session = self.api.open('main', 'anna')
        intent, = envelope['payload']['pending_items']
        self.assertEqual(intent['text'], PLAN)
        for query in (intent['ref'], gist['ref'], {'cue': '保密'}, {'semantic': '保密'}):
            self.assertEqual(session.query_recall(query), dict(rows=[], complete=True))
        self.assertNotIn('保密', str(envelope))
        _, old = self.api.open('vivid', 'anna')
        self.assertEqual(old.query_recall({'cue': '保密'})['rows'][0]['text'], '应该保密。')

    def test_index_failure_and_outer_transaction_do_not_consume_lease(self):
        self.api.encode = lambda _: [False]
        self.reject(self.patch)
        self.api.encode = encode
        self.db.begin(write=True)
        try:
            self.reject(self.patch)
        finally:
            self.db.rollback()
        self.commit()

    def test_lease_expires_during_index_build(self):
        def slow(text):
            self.clock += 5
            return encode(text)

        self.api.encode = slow
        self.reject(self.patch)
        self.api.open('main', 'anna')
        self.assertNotIn(self.token, self.api.sessions)

    def test_native_guard_rejects_foreign_changes_and_audit_replacement(self):
        self.commit()
        before = self.db.info()
        _, session = self.api.open('main', 'anna')
        settle = self.db._settle
        for key in (root('tursom', 1) + 'graph', audit_key('anna', 1)):
            def tamper(candidate, outcome, preview):
                forged = json.loads(outcome)
                forged['private'][key] = {}
                return settle(candidate, json.dumps(forged), preview)

            with patch.object(self.db, '_settle', tamper), self.assertRaisesRegex(ValueError, 'subjective publication'):
                self.api.submit('main', session.registry.token, dict(operations={}))
            self.assertEqual(self.db.info(), before)
        self.api.submit('main', session.registry.token, dict(operations={}))

    def test_concurrent_publisher_invalidates_read_and_write(self):
        with NativeDB(self.path, 'rw') as writer:
            timeline.play(writer, turn(minutes=0))
        self.reject(self.patch)
        with self.assertRaises(PermissionError):
            self.sandbox.query_recall({'cue': '信的下落'})

    def test_unmarked_legacy_gists_still_rank_by_topic(self):
        timeline.mark(self.db, 'legacy', 0, branch=True, activate=False)
        timeline.play(self.db, turn(*(say(f's{i}', '房租8731元。') for i in range(12))), branch='legacy')
        head = timeline.play(self.db, turn(minutes=248 * 1440), branch='legacy')
        view = timeline.local_reader(self.db, head)
        self.assertEqual(retained.cognition_policy(view.get(PREFIX + 'graph')), retained.LEGACY)
        self.assertTrue(all(r['fidelity'] == 'gist' for r in view.memories('anna')))
        self.assertTrue(view.cognition('anna', 5)['relevant_memories'])
        with self.assertRaises(tasks.BadProposal):
            self.api.open('legacy', 'anna')
