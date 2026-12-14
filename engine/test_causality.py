"""Integration tests using only disposable, in-memory overlays."""

import json
import unittest

from beliefs import BeliefEngine
from causality import CausalEvent, EventProjector
from constraints import ConstraintEngine
from overlay import Overlay, thaw


def event(eid='e1', minute=10, **fields):
    return {'event_id': eid, 'valid_time': minute, 'event_type': 'visit', **fields}


def belief(subject='ann', **fields):
    return {'type': 'belief', 'subject': subject, 'proposition': {'heard': ['closed']}, **fields}


def shop(value):
    return {'type': 'constraint', 'target_id': 'shop', 'kind': 'HARD', 'granularity': 'long_term',
            'predicate': 'open', 'op': 'eq', 'value': value}


def candidate():
    return {'type': 'director_candidate', 'candidate_id': 'cafe', 'subgraph_root_id': 'shop',
            'next_eval_minute': 1, 'salience_components': {'interest': 0.7}}


class CausalityTest(unittest.TestCase):
    def setUp(self):
        self.o = Overlay(None)
        self.project = EventProjector().project
        self.query = BeliefEngine().for_subject

    def test_replay_crosses_input_types_and_preserves_original_stamp(self):
        raw = event(recorded_at=999, location_id='scene:cafe', facts={'nested': [{'b': False, 'a': [2]}]},
                    projections_spec=[belief(), candidate()])
        obj = CausalEvent(**raw)
        self.assertIs(self.project(self.o, raw, 4), True)
        self.assertEqual(raw['recorded_at'], 999)
        raw['facts']['nested'][0]['a'].append(3)
        self.assertEqual(obj.facts['nested'][0]['a'], (2,))
        with self.assertRaises(TypeError):
            obj.projections_spec[0]['proposition']['heard'] = ()
        stored = self.o.get('causal/events/e1')
        self.assertEqual(stored['location_id'], 'scene:cafe')
        self.assertEqual(stored['recorded_at'], 4)
        self.assertEqual(self.o.get('director/cafe')['next_eval_minute'], 10)
        child = self.o.fork_child()
        self.assertIs(self.project(child, obj, 5), False)
        self.assertIs(self.project(child, stored, 5), False)
        same = {**raw, 'facts': {'nested': [{'a': [2], 'b': False}]}}
        self.assertIs(self.project(child, same, 6), False)
        for changed in (raw, {**raw, 'facts': {'nested': [{'a': [2], 'b': 0}]}},
                        {**same, 'projections_spec': [belief(subject='bob'), candidate()]}):
            with self.assertRaises(ValueError):
                self.project(child, changed, 7)
        self.assertEqual(child.edits(), {})

    def test_parent_must_exist_in_this_branch_and_not_be_later(self):
        branch = self.o.fork_child()
        self.assertTrue(self.project(branch, CausalEvent(**event()), 2))
        for overlay, parents, minute, node in ((self.o, ['e1'], 11, 3), (branch, ['e1', 'missing'], 11, 3),
                                                (branch, ['e1'], 9, 3), (branch, ['e1'], 11, 1),
                                                (branch, ['e2'], 11, 3), (branch, ['e1', 'e1'], 11, 3)):
            with self.subTest(parents=parents, minute=minute, node=node), self.assertRaises(ValueError):
                self.project(overlay, event('e2', minute, causal_parents=parents), node)
        self.assertTrue(self.project(branch, event('e2', causal_parents=['e1']), 2))
        self.assertEqual(self.o.edits(), {})
        branch.merge_into_parent()
        self.assertIsNotNone(self.o.get('causal/events/e2'))

    def test_subject_records_are_detached_not_objective_facts(self):
        specs = [belief(confidence=0.5), belief('anna', proposition='secret'),
                 belief(proposition='unrelated')]
        self.project(self.o, event(facts={'truth': 'open'}, actor_ids=['bob'], projections_spec=specs), 1)
        rows = self.query(self.o, 'ann')
        self.assertEqual([row['proposition'] for row in rows], [{'heard': ['closed']}, 'unrelated'])
        self.assertNotIn('truth', json.dumps(rows))
        self.assertNotIn('secret', json.dumps(rows))
        self.assertEqual(self.query(self.o, 'bob'), [])
        rows[0]['proposition']['heard'].clear()
        self.assertEqual(self.query(self.o, 'ann')[0]['proposition'], {'heard': ['closed']})
        with self.assertRaises(ValueError):
            self.query(self.o, 'ann/..')

    def test_late_backfill_and_multi_hop_read(self):
        self.project(self.o, event('sale', 10, projections_spec=[shop(True)]), 1)
        self.project(self.o, event('conversation', 20, causal_parents=['sale']), 2)
        self.project(self.o, event('paper', 30, causal_parents=['conversation'],
                                   projections_spec=[belief(attitude='doubts')]), 3)
        self.project(self.o, event('rumor', 15, projections_spec=[belief(attitude='believes')]), 4)
        from unittest.mock import patch
        with patch.object(self.o, 'get', wraps=self.o.get) as get:
            self.assertEqual([r['attitude'] for r in self.query(self.o, 'ann')], ['doubts'])
            self.assertFalse(any(c.args[0].startswith('causal/events/') for c in get.call_args_list))

    def test_close_before_add_preserves_original_indices(self):
        self.project(self.o, event(projections_spec=[shop(True)]), 1)
        specs = [belief(), shop(False), {'type': 'close_persistent', 'target_constraint_id': 'e1:c:0'}]
        change = event('e2', 20, projections_spec=specs)
        self.assertTrue(self.project(self.o, change, 3))
        self.assertFalse(self.project(self.o, change, 4))
        history = ConstraintEngine().resolve_effective_constraints(self.o, 'shop')
        self.assertEqual([(c['constraint_id'], c['valid_from'], c['valid_to']) for c in history],
                         [('e1:c:0', 10, 20), ('e2:c:1', 20, None)])
        self.assertEqual(history[1]['recorded_at'], 3)

    def test_failed_nested_projection_rolls_back_deletes_and_writes(self):
        self.project(self.o, event(projections_spec=[shop(True), candidate()]), 1)
        outer = self.o.fork_child()
        outer.put('scratch', {'keep': True})
        before = thaw(dict(outer.scan_prefix('')))
        specs = [{'type': 'close_persistent', 'target_constraint_id': 'e1:c:0', 'closed_at': 20},
                 belief(), shop(False), candidate(), shop(True)]
        with self.assertRaises(ValueError):
            self.project(outer, event('e2', 20, projections_spec=specs), 2)
        self.assertEqual(thaw(dict(outer.scan_prefix(''))), before)
        self.assertEqual(outer.edits(), {'scratch': {'keep': True}})
        self.assertTrue(self.project(outer, event('e2', 20, projections_spec=specs[:-1]), 2))
        self.assertEqual(self.query(self.o, 'ann'), [])
        self.assertEqual(len(self.query(outer, 'ann')), 1)

    def test_reject_invalid_keys_types_and_specs(self):
        for patch in ({'event_id': 'bad/id'}, {'event_type': ''}, {'valid_time': True}, {'valid_time': -1},
                      {'facts': []}, {'facts': {'deep': [{1: 2}]}}, {'facts': {'': 3}},
                      {'facts': {'data': {1}}}, {'facts': {'bad': float('nan')}}, {'actor_ids': 'ann'},
                      {'causal_parents': [None]}, {'location_id': 'a/b'}, {'extra': 1},
                      {'projections_spec': [False]}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.project(self.o, {**event(), **patch}, 1)
        for spec in ({'type': 'unknown'}, belief('a/b'), belief(confidence=True), belief(proposition={}),
                     belief(facts={'private': 1}), {'type': 'director_candidate'}, {'type': 'constraint'}):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.project(self.o, event(projections_spec=[belief(), spec]), 1)
        with self.assertRaises(ValueError):
            self.project(self.o, event(), False)
        self.assertEqual(self.o.edits(), {})


if __name__ == '__main__':
    unittest.main()
