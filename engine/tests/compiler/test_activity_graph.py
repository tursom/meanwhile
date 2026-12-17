"""Activity snapshots and intrinsic traversal, without a story store."""

from copy import deepcopy
import unittest

import scenes
import state
from worldgraph import GraphData, GraphEdits, WorldGraph, _changed, graph_objects


ID = '@activity/search_1'
TURN = dict(input='test', narration='test', minutes=0)


class ActivityGraphTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        facts = state.initial(seed=19)
        facts['items']['ledger'] = dict(name='ledger', location=dict(scene='street', relation='at'))
        cls.base = state.advance(state.normalize(facts), dict(TURN, minutes=2))

    def setUp(self):
        self.facts = deepcopy(self.base)
        self.row = dict(actor='anna', gen=1, kind='search', status='active', started_at=0, committed_until=2,
                        completed_checkpoints=[dict(stage='drawer', at=2)],
                        plan=dict(locks=['character:anna/hands', 'scene:street/desk', 'item:ledger'],
                                  deadline=10, checkpoints=[dict(stage='private_future_stage', at=6)]))
        self.facets = [dict(minute=2, type='visual.open_drawer', source='street'),
                       dict(minute=2, type='auditory.rustle', source='street', amplitude='low')]
        self.facts['graph'].update(activities={ID: self.row}, activity_facets=self.facets)

    def test_optional_rows_roundtrip_and_later_turn(self):
        self.assertEqual(GraphData(activities={}, activity_facets=[]).model_dump(), GraphData().model_dump())
        self.assertNotIn('activities', self.base['graph'])
        self.assertNotIn('activity_facets', self.base['graph'])
        changes = {('graph', 'activities', ID), ('graph', 'activity_facets')}
        self.assertEqual(set(_changed(self.base, self.facts)), changes)
        self.assertEqual(set(_changed(self.facts, self.base)), changes)
        for plan in ({}, dict(amplitude='high')):
            self.row['plan'].update(plan)
            normalized = state.normalize(self.facts)
            self.assertEqual(normalized['graph'], self.facts['graph'])
            after = WorldGraph(normalized).commit(TURN).snapshot
            self.assertEqual(after['graph'], self.facts['graph'])
            self.assertEqual(after['generations'], self.base['generations'])

    def test_live_query_and_traversal_do_not_publish_plans(self):
        self.facts['graph']['projections']['work'] = dict(edges=['core.PerformedBy', 'core.OccupiesItem'],
                                                         direction='both')
        for status in ('active', 'paused'):
            self.row['status'] = status
            graph = WorldGraph(self.facts)
            expected = [dict(id=ID, type='search', actor='anna', scene='street', status=status)]
            self.assertEqual(graph.activities_in('street'), expected)
            self.assertEqual(graph.activities_in('entrance'), [])
            graph.activities_in('street')[0].clear()
            self.assertEqual(graph.activities_in('scene:street'), expected)
            vertex = dict(ref=ID, type='core.Activity', path=['graph', 'activities', ID])
            self.assertIn(vertex, graph_objects(self.facts))
            self.assertIn(vertex, graph.topology()['vertices'])
            self.assertEqual(graph.path('work', 'character:anna', 'item:ledger')['path'],
                             ['character:anna', ID, 'item:ledger'])
            links = graph.neighbors('all', ID)['outgoing']
            self.assertCountEqual(links, [dict(type='core.PerformedBy', target='character:anna'),
                                          dict(type='core.LocatedIn', target='scene:street'),
                                          dict(type='core.OccupiesCharacter', target='character:anna', slot='hands'),
                                          dict(type='core.OccupiesScene', target='scene:street', slot='desk'),
                                          dict(type='core.OccupiesItem', target='item:ledger')])
            for projection in (graph.neighbors('all', ID), graph.topology(), scenes.view(self.facts, 'anna', graph)):
                self.assertNotIn('private_future_stage', str(projection))
                self.assertNotIn('auditory.rustle', str(projection))

    def test_generation_and_terminal_history(self):
        self.facts['generations']['character:anna'] += 1
        for status in ('active', 'paused'):
            self.row['status'] = status
            with self.assertRaises(ValueError):
                state.normalize(self.facts)
        self.row['plan']['checkpoints'].clear()
        for status in ('completed', 'failed', 'interrupted'):
            self.row['status'] = status
            graph = WorldGraph(self.facts)
            self.assertEqual(graph.activities_in('street'), [])
            self.assertEqual(graph.neighbors('all', ID)['outgoing'], [])
        self.facts['generations']['character:anna'] -= 1
        graph = WorldGraph(self.facts)
        self.assertEqual(graph.activities_in('street'), [])
        self.assertEqual(graph.neighbors('all', ID)['outgoing'],
                         [dict(type='core.PerformedBy', target='character:anna')])

    def test_reject_forged_rows_and_links(self):
        for edits in (dict(activities={ID: self.row}), dict(activity_facets=self.facets)):
            with self.assertRaises(ValueError):
                GraphEdits.model_validate(edits)
        for data in (dict(activities={'@activity/walk_1': self.row}),
                     dict(activities={ID: dict(self.row, intention_ref='private')}),
                     dict(activity_facets=[dict(self.facets[0], amplitude=None)])):
            with self.assertRaises(ValueError):
                GraphData.model_validate(data)
        graph = WorldGraph(self.facts)
        for edits in (dict(nodes={'fake': dict(type='core.Activity')}),
                      dict(edges={'fake': dict(type='core.PerformedBy', source=ID, target='character:tursom')}),
                      dict(rules={'fake': dict(kind='signal', source=ID, target='core.Scene',
                                               projection='sound', reach=1, message='fake')})):
            with self.assertRaises(ValueError):
                graph.commit(dict(TURN, graph=edits))
        self.assertEqual(graph.snapshot['graph'], self.facts['graph'])
