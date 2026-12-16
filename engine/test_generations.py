from copy import deepcopy
import unittest

from native_db import temporary
import state
import timeline
from test_scheduling import delayed
from test_timers import graph, turn
from test_visits import invite
import visits


class Generations(unittest.TestCase):
    def root(self):
        data = state.initial('春节')
        data['graph'].update({k: v for k, v in graph().items() if k in ('nodes', 'node_types')})
        data['rewrites'].update(transforms={'demo.Dim': {
            'roles': {'gem': 'graph.Crystal'}, 'record': {'type': 'demo.Dimmed'},
            'effects': [{'write': {'owner': 'gem', 'field': 'energy', 'op': 'decrease', 'value': 1}}]}},
            scheduled=['demo.Dim'])
        return state.normalize(data)

    def database(self):
        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        return db

    def test_receipts_survive_reuse_fork_and_copy(self):
        db = self.database()
        root = self.root()
        timeline.start(db, root)
        action = delayed(expected_generations={'gem': 1})['action']
        first = timeline.play(db, turn(0, actions=[action], timers={'old': delayed()}))
        removed = timeline.play(db, turn(0, graph={'nodes': {'gem': None}}))
        self.assertFalse(timeline.load(db, removed)['timers'])
        new = timeline.play(db, turn(0, graph={'nodes': graph()['nodes']}))
        self.assertEqual(timeline.load(db, new)['generations']['node:gem'], 2)
        for bad in (turn(0, actions=[action]), turn(0, timers={'old': delayed(expected_generations={'gem': 1})})):
            with self.assertRaisesRegex(ValueError, '代次'):
                timeline.play(db, bad)
            self.assertEqual(timeline.active(db)[1], new)
        second = timeline.play(db, turn(6, actions=[delayed()['action']]))
        copy = self.database()
        timeline.export(db, copy, second)
        for source in (db, copy):
            for node, number in ((first, 1), (second, 2)):
                saved = timeline.load(source, node)
                outcome, = saved['turn']['outcomes']
                self.assertEqual(outcome['generations'], {'gem': number})
                self.assertEqual(saved['graph']['nodes']['gem']['properties']['energy'], 14)
        timeline.mark(db, '未替换', first, branch=True)
        alternate = timeline.play(db, turn(6))
        self.assertEqual(timeline.load(db, alternate)['turn']['outcomes'][0]['generations'], {'gem': 1})

    def test_role_check_and_timer_binding(self):
        root = self.root()
        for expected in ({'gone': 1}, {'gem': 0}, {'gem': True}, {'gem': 3}):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                state.advance(root, turn(0, actions=[delayed(expected_generations=expected)['action']]))
        data = state.advance(root, turn(0, timers={'old': delayed()}))
        self.assertEqual(data['timers']['old']['bindings'], {'node:gem': 1})
        data['generations']['node:gem'] = 2
        with self.assertRaisesRegex(ValueError, '代次'):
            state.normalize(data)
        with self.assertRaisesRegex(ValueError, '代'):
            state.advance(data, turn(5))

    def test_visitor_and_edge_replacement(self):
        data = state.initial()
        guest = invite(data, data, 'anna')
        back = invite(visits.depart(guest, 'guest'), data, 'anna')
        self.assertEqual(guest['generations']['character:guest'], 1)
        self.assertEqual(back['generations']['character:guest'], 2)
        data = state.advance(state.initial(story_id='herbalist'), turn(0, graph=graph()))
        edge = deepcopy(data['graph']['edges']['fast'])
        edge['properties']['rate'] = 3
        same = state.advance(data, turn(0, graph={'edges': {'fast': edge}}))
        self.assertEqual(same['generations']['edge:fast'], 1)
        edge['source'] = 'character:keeper'
        other = state.advance(same, turn(0, graph={'edges': {'fast': edge}}))
        self.assertEqual(other['generations']['edge:fast'], 2)
