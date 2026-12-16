"""Facet settlement on private in-memory working copies, without a timeline."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from contracts import for_registry
from domains import evolution
import meanwhile_native
from state import initial


def action(kind, key='a', who='sleeper', **params):
    return dict(id=key, type=kind, roles={'actor': 'node:' + who}, params=params)


class NativeFacetsTest(unittest.TestCase):
    def setUp(self):
        self.state = initial(story_id='chime', seed=1)
        self.turn = for_registry(self.state['definitions']).turn
        self.rt = self.state['evolution']
        self.rt['active'] = 'sleeper'
        self.rt['facets']['sleeper']['position'] = 'node:tower'

    def play(self, *actions, ticks=0, private=False):
        advance = dict(clock='chime.Dream', ticks=ticks) if ticks else dict(event_only=True)
        request = self.turn.model_validate(dict(input='试', narration='完成', advance=advance, actions=list(actions)))
        return evolution.play(deepcopy(self.state) if private else self.state, request)

    def test_one_dispatch_per_entry(self):
        with patch.object(meanwhile_native, 'facets_play', wraps=meanwhile_native.facets_play) as play, \
                patch.object(meanwhile_native, 'facets_native', wraps=meanwhile_native.facets_native) as native:
            self.play(action('chime.Wake'))
            self.assertEqual(evolution.native(self.rt, 1)['actual_until'], 1)
        play.assert_called_once()
        native.assert_called_once_with(self.rt, 1)

    def test_reaction_stops_serial_actions_and_keeps_parent_and_program_ids(self):
        self.rt['programs']['chime.Remember']['emit'] = dict(type='chime.Stop', decision=True, reason='暂停')
        ring = action('chime.Ring')
        receipt = self.play(ring, action('chime.Stay', 'b'), ticks=1)
        self.assertEqual(receipt['actions'], [ring])
        self.assertEqual(receipt['narration'], '暂停')
        source, reaction = receipt['evolution_report']['events']
        self.assertEqual(source['id'], 'chime.Dream:1')
        self.assertEqual(self.rt['queue'][-1]['parent'], source['id'])
        self.assertEqual(reaction['parents'], [source['id']])
        self.assertEqual(len(reaction['id']), 64)
        self.assertEqual(self.rt['serials'], {'chime.Dream': 2})
        ack = action('core.Acknowledge')
        for invalid in (dict(ack, params={'x': 1}), dict(ack, expected_generations={'actor': 1}),
                        dict(ack, roles={'actor': 'node:body'})):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, '确认动作'):
                self.play(invalid, private=True)
        self.assertEqual(self.play(ack)['actions'], [ack])
        self.assertEqual(self.rt['pending']['sleeper'], [])

    def test_program_prefix_and_jobs_stop_before_later_delivery(self):
        threshold = self.rt['programs']['chime.Burn']['thresholds'][0]
        threshold.update(crosses_down=12, decision=True, reason='停')
        before = deepcopy(self.rt['queue'])
        receipt = self.play(action('chime.Wake'), ticks=20)
        report = receipt['evolution_report']
        self.assertEqual((report['requested_until'], report['actual_until'], report['reason']), (20, 3, '停'))
        self.assertEqual(self.rt['jobs']['last']['chime.Dream'], 3)
        self.assertEqual(self.rt['queue'], before)
        self.assertEqual(receipt['actions'], [])
        self.assertEqual(self.rt['active'], 'sleeper')

    def test_same_tick_order_and_bounded_inbox(self):
        self.rt['programs']['chime.Burn']['thresholds'][0]['crosses_down'] = 5
        tide, knock = self.rt['queue']
        self.rt['queue'] = [dict(tide, at=10, message=str(i), decision=False, choices=[]) for i in range(65)]
        self.rt['queue'].extend([knock, dict(tide, at=10)])
        self.play(action('chime.Repair'))
        report = self.play(ticks=12)['evolution_report']
        events = report['events']
        self.assertEqual([e['type'] for e in events[:2]], ['chime.Extinguished', 'chime.Repaired'])
        self.assertEqual([e['message'] for e in events[2:]], [str(i) for i in range(65)] + [tide['message']])
        self.assertEqual(report['actual_until'], 10)
        self.assertEqual(self.rt['queue'], [knock])
        self.assertEqual(self.rt['inbox']['sleeper'], [
            {k: e[k] for k in ('type', 'message', 'at')} for e in events[-64:]])

    def test_sorted_channels_and_both_grants_rechecked_at_delivery(self):
        self.rt['bridges']['chime.A'] = dict(self.rt['bridges']['chime.Radio'], emit='chime.First')
        self.play(action('chime.Ring'), ticks=1)
        self.play(action('chime.Wake'))
        for right in ('PROJECT_OUT', 'INGEST'):
            domain = evolution._bind(self.rt)
            grants = domain.authority.export()['grants']
            domain.authority.revoke(next(k for k, grant in grants.items() if grant['action'] == right))
            with self.subTest(right=right), patch.object(evolution, '_bind', return_value=domain), \
                    self.assertRaises(PermissionError):
                evolution.native(deepcopy(self.rt), 10)
        report = evolution.native(self.rt, 10)
        self.assertEqual([e['bridge'] for e in report['events']], ['chime.A', 'chime.Radio'])
        self.assertEqual(report['actual_until'], 2)
        with self.assertRaisesRegex(ValueError, '请先回应'):
            evolution.native(self.rt, 1)

    def test_guard_does_not_read_another_layer_on_the_same_clock(self):
        self.rt['layers']['chime.Other'] = dict(space='abstract', clock='chime.Dream')
        nodes = self.rt['graph']['nodes']
        nodes['remote'] = dict(nodes['lamp'], layer='chime.Other')
        self.rt['owners']['remote'] = 'chime.Dream'
        self.rt['programs']['chime.Gauge'] = {
            'ir': 'story.graph/1', 'select': {'lamp': 'chime.Lamp'}, 'derive': {'chime.Level': 1}}
        self.rt['bindings']['chime.Level'] = 'chime.Gauge'
        guard = dict(node='lamp', field='chime.Level', maximum=1)
        self.rt['actions']['chime.Stay']['guard'] = guard
        stay = action('chime.Stay')
        self.assertEqual(self.play(stay)['actions'], [stay])
        guard['node'] = 'remote'
        with self.assertRaisesRegex(ValueError, '派生值'):
            self.play(stay)

    def test_duration_identity_and_batch_constraints(self):
        ring = action('chime.Ring')
        for message, actions in [('累计动作耗时', [ring, action('chime.Ring', 'b')]),
                                 ('动作 ID 重复', [ring, ring]),
                                 ('身份不符', [dict(ring, expected_generations={'actor': 1})]),
                                 ('并发意图', [ring, action('chime.Repair', 'b')]),
                                 ('切换必须单独', [action('chime.Wake')])]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.play(*actions, ticks=1, private=True)

    def test_clockless_serials_and_bounds(self):
        self.rt['layers']['chime.Void'] = dict(space='abstract')
        self.rt['facets']['void'] = dict(actor=self.rt['facets']['body']['actor'], layer='chime.Void', position='native')
        self.rt['active'] = 'void'
        self.rt['actions']['chime.Call'] = dict(facet='void', duration=0, move=False, emit='chime.Called')
        event, = self.play(action('chime.Call', who='void'))['evolution_report']['events']
        self.assertEqual((event['id'], event['clock'], event['at']), ('void:1', None, 0))
        self.rt['active'] = 'sleeper'
        self.rt['queue'] = [self.rt['queue'][1]] * 4096
        with self.assertRaisesRegex(ValueError, '域任务队列'):
            self.play(action('chime.Ring'), ticks=1, private=True)
        self.rt['active'] = 'body'
        with self.assertRaisesRegex(ValueError, '局部时钟溢出'):
            evolution.native(self.rt, 10**18)
