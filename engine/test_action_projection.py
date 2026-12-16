"""Receipt projections, with disposable overlays and temporary native timelines only."""

from copy import deepcopy
import json
from types import SimpleNamespace
import unittest

import action_projection as projection
from beliefs import BeliefEngine
from causality import EventProjector, ImmutableFactConflict
from constraints import ConstraintEngine, ConstraintViolation
from native_db import temporary
from overlay import Overlay, thaw
from simulation import SimulationPipeline
import state
import story
import timeline
from worldgraph import WorldGraph


def declaration():
    return {
        'event': {'summary': '收据已交付', 'participants': ['actor'], 'witnesses': ['recipient'],
                  'perspectives': {'recipient': '看见一张纸'}},
        'causal': {'actors': ['actor'], 'targets': ['recipient'],
                   'beliefs': [{'subject': 'actor', 'proposition': '手续办妥', 'confidence': 0.8}],
                   'constraints': [{'target': 'recipient', 'predicate': 'exists', 'value': True}]},
    }


def receipt(key='private_01', at=3):
    return {'id': key, 'type': 'example.Delivered', 'at': at,
            'roles': {'actor': 'character:anna', 'recipient': 'character:tursom', 'parcel': 'item:private'},
            'params': {'code': 'private'}, 'effects': [{'before': 91234, 'after': 0}],
            'captured': {'slot': 'private'}}


class ReceiptTest(unittest.TestCase):
    def setUp(self):
        self.data = state.initial(seed=3)
        self.spec = declaration()
        self.data['rewrites'].update(
            projections={'example.Delivered': self.spec},
            transforms={'example.Deliver': {'roles': {'actor': 'core.Character', 'recipient': 'core.Character',
                                                      'parcel': 'core.Item'},
                                            'record': {'type': 'example.Delivered'}}})
        self.data['step'] = 4
        self.data['world']['elapsed_minutes'] = 8
        self.data['turn'].update(minutes=6, outcomes=[receipt()])
        self.store = Overlay()

    def test_only_authorized_summaries_and_explicit_facts(self):
        projection.validate(self.data)
        before = deepcopy(self.data)
        projection.project(self.data)
        projection.project_causal(self.store, self.data, 19)
        graph = WorldGraph._from_validated(self.data)
        from domains.experience import encode
        def accounts(who):
            return [encode(who, key, event, i, imported=False, turn=0, minute=8)
                    for i, (key, event) in enumerate(self.data['graph']['events'].items())]
        actor, = graph.audit_accounts('anna', scope=accounts('anna'))
        witness, = graph.audit_accounts('tursom', scope=accounts('tursom'))
        self.assertEqual(actor['event'], witness['event'])
        self.assertEqual((actor['role'], actor['summary']), ('core.Participated', '收据已交付'))
        self.assertEqual((witness['role'], witness['summary']), ('core.Witnessed', '看见一张纸'))
        self.assertNotIn('private', json.dumps([actor, witness]))
        belief, = BeliefEngine().for_subject(self.store, 'character:anna')
        self.assertEqual(belief['proposition'], '手续办妥')
        self.assertNotIn('private', json.dumps(belief))
        self.assertFalse(BeliefEngine().for_subject(self.store, 'character:tursom'))
        event = thaw(self.store.get('causal/events/' + belief['source_event_id']))
        self.assertEqual(event['facts'], {'outcome_id': 'private_01'})
        self.assertEqual(event['actor_ids'], ['character:anna'])
        self.assertEqual(event['target_ids'], ['character:tursom'])
        self.assertNotIn('91234', json.dumps(self.store.edits()))
        fact, = ConstraintEngine.resolve_effective_constraints(self.store, 'character:tursom')
        self.assertEqual((fact['valid_from'], fact['valid_to'], fact['recorded_at']), (3, 4, 19))
        before['graph']['events'] = deepcopy(self.data['graph']['events'])
        replay = self.store.fork_child()
        projection.project(self.data)
        projection.project_causal(replay, self.data, 19)
        self.assertEqual(self.data, before)
        self.assertEqual(replay.edits(), {})
        with self.assertRaises(ValueError):
            EventProjector().project(Overlay(), event, 19)
        self.spec['event']['summary'] = '改写'
        with self.assertRaises(ImmutableFactConflict):
            projection.project(self.data)
        self.spec['causal']['beliefs'][0]['confidence'] = 0.1
        with self.assertRaises(ImmutableFactConflict):
            projection.project_causal(replay, self.data, 19)
        self.assertFalse(replay.edits())

    def test_unconfigured_and_reference_only_do_not_grant_knowledge(self):
        self.data['turn']['outcomes'].append(dict(receipt('other'), type='example.Other'))
        self.spec.clear()
        self.spec['causal'] = True
        projection.validate(self.data)
        projection.project(self.data)
        projection.project_causal(self.store, self.data, 5)
        self.assertFalse(self.data['graph']['events'])
        event, = self.store.edits().values()
        self.assertEqual(event['facts'], {'outcome_id': 'private_01'})
        self.assertFalse(event['actor_ids'] or event['target_ids'] or event['projections_spec'])

    def test_invalid_declarations_rejected_at_link_time(self):
        for spec in ({}, {'causal': 1}, {'causal': {}}, {'event': {'summary': 'x', 'participants': ['parcel']}},
                     {'event': {'summary': 'x', 'participants': ['actor'], 'perspectives': {'recipient': 'y'}}},
                     {'causal': {'actors': ['unknown']}}, {'causal': {'facts': {'effects': True}}},
                     {'causal': {'beliefs': [{'subject': 'parcel', 'proposition': 'x'}]}},
                     {'causal': {'constraints': [{'target': 'actor', 'predicate': 'balance', 'value': True}]}}):
            self.data['rewrites']['projections']['example.Delivered'] = spec
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                projection.validate(self.data)

    def test_bad_second_receipt_cannot_publish_first(self):
        outcomes = self.data['turn']['outcomes']
        for second in (receipt(), receipt('future', 9), receipt('past', 1),
                       dict(receipt('alias'), roles={'actor': 'character:anna', 'recipient': 'character:anna'})):
            outcomes[1:] = [second]
            with self.subTest(second=second), self.assertRaises(ValueError):
                projection.project(self.data)
            self.assertFalse(self.data['graph']['events'])
        outcomes[1:] = [receipt('later', 6)]
        opposite = dict(type='constraint', target_id='character:tursom', kind='HARD', granularity='point',
                        predicate='exists', op='eq', value=False)
        EventProjector().project(self.store, dict(event_id='prior', event_type='history', valid_time=6,
                                                  projections_spec=[opposite]), 1)
        before = self.store.edits()
        with self.assertRaises(ConstraintViolation):
            projection.project_causal(self.store, self.data, 7)
        self.assertEqual(self.store.edits(), before)


class TimelineTest(unittest.TestCase):
    def setUp(self):
        self.db = temporary()
        self.addCleanup(self.db.close)
        timeline.schema(self.db)
        root = state.initial(seed=3)
        root['rewrites']['projections']['economy.Paid'] = declaration()
        root['rewrites']['transforms']['example.Check'] = {
            'roles': {'place': 'core.Scene'}, 'effects': [], 'record': {'type': 'example.Checked'}}
        root['rewrites']['scheduled'] = ['example.Check']
        root['rewrites']['projections']['example.Checked'] = {
            'causal': {'constraints': [{'target': 'place', 'predicate': 'exists', 'value': True}]}}
        timeline.start(self.db, state.normalize(root))
        self.db.commit()
        self.start = timeline.active(self.db)[1]
        self.cash = root['characters']['tursom']['cash']
        self.turn = dict(input='支付', narration='已付。', minutes=10,
                         payments=[{'from': 'tursom', 'to': 'anna', 'amount': 5, 'reason': 'private'}])

    def preview(self):
        return SimulationPipeline().execute_turn('main', None, self.db, dry_run=True, turn=self.turn)

    def test_preview_single_debit_immutable_memory_and_branch_isolation(self):
        before = self.db.info()
        with self.db:
            self.db.begin()
            self.preview()
        self.assertEqual(self.db.info(), before)
        node = timeline.play(self.db, self.turn)
        view = timeline.reader(self.db, node)
        self.assertEqual(view.full()['characters']['tursom']['cash'], self.cash - 5)
        memory, = view.memories('anna')
        self.assertEqual(memory['summary'], '看见一张纸')
        _, event = next(view.items('causal/events/'))
        self.assertEqual(event['recorded_at'], node)
        self.assertEqual(event['facts']['outcome_id'], view.hot['turn']['outcomes'][0]['id'])
        with self.assertRaises(ValueError):
            timeline.play(self.db, dict(input='x', narration='x', minutes=0,
                                        graph={'events': {memory['event']: None}}))
        timeline.mark(self.db, 'other', self.start, branch=True)
        branch = timeline.reader(self.db, timeline.active(self.db)[1])
        self.assertFalse(branch.memories('anna'))
        self.assertFalse(list(branch.items('causal/events/')))
        self.assertEqual(branch.full()['characters']['tursom']['cash'], self.cash)

    def test_history_conflict_aborts_preview_and_publication(self):
        opposite = dict(type='constraint', target_id='character:anna', kind='HARD', granularity='point',
                        predicate='exists', op='eq', value=False)
        self.turn['simulation'] = {'events': [dict(event_id='prior', event_type='history', projections_spec=[opposite])]}
        before = self.db.info()
        with self.db:
            self.db.begin()
            with self.assertRaises(ConstraintViolation):
                self.preview()
            args = SimpleNamespace(query='preview', draft=self.turn, brief=True)
            with self.assertRaises(ConstraintViolation):
                story.inspect_graph(timeline.load(self.db, self.start), args, db=self.db, node=self.start,
                                    agent_version='test', emit=self.fail)
        self.assertEqual(self.db.info(), before)
        with self.assertRaises(ConstraintViolation):
            timeline.play(self.db, self.turn)
        self.assertEqual(timeline.active(self.db)[1], self.start)
        self.assertFalse(timeline.reader(self.db, self.start).memories('anna'))

    def test_interrupted_draft_does_not_generate_payment_or_projection(self):
        task = dict(task_id='wake', due_time=5, requires_player_decision=True,
                    event=dict(event_id='call', event_type='call'))
        timers = {key: dict(after=minute, action=dict(id=key, type='example.Check', roles={'place': 'scene:cafe'}))
                  for key, minute in [('before', 2), ('after', 6)]}
        timeline.play(self.db, dict(input='x', narration='x', minutes=0, timers=timers, simulation={'schedule': [task]}))
        self.assertEqual(self.preview()['actual_end_time'], 5)
        view = timeline.reader(self.db, timeline.play(self.db, self.turn))
        self.assertEqual(view.now, 5)
        self.assertEqual(view.full()['characters']['tursom']['cash'], self.cash)
        self.assertFalse(view.memories('anna'))
        receipt, = view.hot['turn']['outcomes']
        self.assertEqual(receipt['type'], 'example.Checked')
        self.assertEqual(set(view.hot['timers']), {'after'})
        (_, event), = view.items('causal/events/outcome:')
        self.assertEqual((event['valid_time'], event['facts']['outcome_id']), (2, receipt['id']))
        self.assertIsNotNone(view.get('causal/events/call'))


if __name__ == '__main__':
    unittest.main()
