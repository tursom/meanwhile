import unittest
from copy import deepcopy
from unittest.mock import patch

from domains import evolution
from native_db import temporary
import state
import story
import timeline


def wait(minutes, **kwargs):
    return dict(input='等待', narration='等完了。', minutes=minutes, **kwargs)


def pulse(kind=None, ticks=0, who='sleeper', **params):
    advance = {'clock': 'chime.Dream', 'ticks': ticks} if ticks else {'event_only': True}
    actions = [] if not kind else [dict(id='a', type='chime.'+kind, roles={'actor': 'node:'+who}, params=params)]
    return dict(input='试试', narration='做完了。', advance=advance, actions=actions)


class EvolutionTest(unittest.TestCase):
    def setUp(self):
        self.db = temporary()
        self.addCleanup(self.db.close)
        timeline.schema(self.db)
        timeline.start(self.db, state.initial(story_id='chime', seed=1))
        self.db.commit()

    def play(self, draft):
        db = self.db
        node = timeline.active(db)[1]
        before = timeline.load(db, node)
        info = db.info()
        with db:
            db.begin()
            preview, _ = story.preview_turn(before, draft, db=db, node=node, agent_version='v')
        self.assertEqual(db.info(), info)
        after = timeline.load(db, timeline.play(db, draft))
        self.assertEqual(after, preview)
        return after

    def ring(self):
        self.play(wait(100))
        self.play(pulse('Sleep', who='body'))
        at_tower = self.play(pulse('Walk', 5, to='node:tower'))
        self.assertEqual(at_tower['world']['elapsed_minutes'], 100)
        self.assertEqual(at_tower['characters']['traveler']['spatial']['scene'], 'room')
        split = timeline.active(self.db)[1]
        rung = self.play(pulse('Ring', 1))
        sent = rung['turn']['evolution_report']['events'][0]
        nodes = rung['evolution']['graph']['nodes']
        self.assertEqual(nodes['mind']['properties']['bells'], 1)
        self.assertEqual(nodes['lamp']['properties']['fuel'], 9)
        self.play(pulse('Wake'))
        return split, sent

    def test_fork_and_replay(self):
        split, sent = self.ring()
        heard = self.play(wait(10))
        self.assertEqual(heard['world']['elapsed_minutes'], 102)
        report = heard['turn']['evolution_report']
        self.assertEqual(report['events'][0]['parent'], sent['id'])
        self.assertTrue(report['interrupted'])
        with self.assertRaises(ValueError):
            timeline.play(self.db, wait(1))
        self.play(pulse('Listen', who='body'))
        self.assertEqual(self.play(wait(1))['turn']['evolution_report']['events'][0]['type'], 'chime.Knock')
        timeline.mark(self.db, 'other', split, branch=True)
        flood = self.play(pulse('Walk', 20, to='node:pier'))
        self.assertEqual(flood['evolution']['times']['chime.Dream'], 8)
        self.assertEqual(flood['evolution']['facets']['sleeper']['position'], 'node:tower')
        self.assertEqual(flood['turn']['actions'], [])
        self.play(pulse('Wake'))
        other = self.play(wait(3))
        self.assertEqual([m['type'] for m in other['evolution']['inbox']['body']], ['chime.Knock'])

    def test_bridge_rechecks_both_grants_before_delivery(self):
        self.ring()
        node = timeline.active(self.db)[1]
        before = timeline.load(self.db, node)
        for action in ('PROJECT_OUT', 'INGEST'):
            binding = evolution._bind(before['evolution'])
            grants = binding.authority.export()['grants']
            binding.authority.revoke(next(k for k, g in grants.items() if g['action'] == action))
            with self.subTest(action=action), patch.object(evolution, '_bind', return_value=binding), \
                    self.assertRaises(PermissionError):
                timeline.play(self.db, wait(3))
            self.assertEqual(timeline.active(self.db)[1], node)
            self.assertEqual(timeline.load(self.db, node), before)
        self.assertTrue(self.play(wait(3))['turn']['evolution_report']['interrupted'])

    def test_bridge_payload_and_reciprocal_route(self):
        self.ring()
        rt = timeline.load(self.db, timeline.active(self.db)[1])['evolution']
        rt['bridges']['chime.Return'] = {**rt['bridges']['chime.Radio'], 'from': 'body', 'to': 'sleeper',
                                        'on': 'chime.Listened', 'decision': False, 'choices': []}
        rt['bridges']['chime.Second'] = dict(rt['bridges']['chime.Return'], emit='chime.Second')
        domain = evolution._bind(rt)
        domain.signal('chime.Return', rt['bridges']['chime.Return'])
        domain.signal('chime.Second', rt['bridges']['chime.Second'])
        with self.assertRaises(ValueError):
            domain.signal('chime.Radio', rt['bridges']['chime.Radio'])
        forged = deepcopy(rt)
        next(t for t in forged['queue'] if t['bridge'])['message'] = 'not a projected signal'
        with self.assertRaisesRegex(ValueError, '通道'):
            evolution.native(forged, 3)
        self.assertEqual(evolution.native(rt, 3)['actual_until'], 102)

    def test_simulation_and_clock_stop_together(self):
        self.play(wait(0, simulation={'schedule': [
            {'task_id': 'sale', 'due_time': 102, 'event': {'event_id': 'sale', 'event_type': 'menu_update',
             'location_id': 'scene:room', 'facts': {'menu': {'茶': 5}}}},
            {'task_id': 'after', 'due_time': 103, 'event': {'event_id': 'after', 'event_type': 'later'}}]}))
        self.ring()
        heard = self.play(wait(10, changes={'memory': {'next': '未来'}}))
        self.assertEqual(heard['scenes']['room']['menu'], {'茶': 5})
        self.assertNotEqual(heard['memory']['next'], '未来')
        self.assertEqual(heard['world']['elapsed_minutes'], 102)
        self.assertIsNone(timeline.reader(self.db, timeline.active(self.db)[1]).get('causal/events/after'))

    def test_closed_scope_and_rollback(self):
        initial = self.play(pulse('Sleep', who='body'))
        for draft in (wait(1), pulse('Ring', 1), pulse('Walk', 1, to='node:pier'),
                      {**pulse(), 'minutes': 0}, {**pulse(), 'advance': {'clock': 'chime.Real', 'ticks': 10}},
                      {**pulse(), 'evolution_report': {}}, pulse('Sleep', who='body')):
            with self.subTest(draft=draft), self.assertRaises(ValueError):
                timeline.play(self.db, draft)
        self.assertEqual(timeline.load(self.db, timeline.active(self.db)[1]), initial)

    def test_retroactive_annotation_not_rewrite(self):
        self.play(wait(10))
        note = {'event_type': 'note', 'event_id': 'earlier', 'valid_time': 1, 'facts': {'text': '旧记录'}}
        self.play(wait(1, simulation={'events': [note]}))
        with self.assertRaisesRegex(ValueError, '分叉'):
            timeline.play(self.db, wait(2, simulation={'events': [dict(note, event_id='change', event_type='rain')]}))

    def test_activity_and_threshold_in_real_turns(self):
        self.play(pulse('Sleep', who='body'))
        self.play(pulse('Repair'))
        self.play(pulse(ticks=4))
        pause = pulse('Pause', job='a')
        pause['actions'][0]['id'] = 'pause'
        self.play(pause)
        self.play(pulse(ticks=4))
        self.play(pulse('Stay'))
        dark = self.play(pulse(ticks=16))
        events = dark['turn']['evolution_report']['events']
        self.assertEqual([(e['type'], e['at']) for e in events], [('chime.Extinguished', 15)])
        self.assertEqual(dark['evolution']['graph']['nodes']['lamp']['properties']['fuel'], 0)
        resume = pulse('Resume', job='a')
        resume['actions'][0]['id'] = 'resume'
        self.play(resume)
        done = self.play(pulse(ticks=6))
        self.assertEqual(done['turn']['evolution_report']['events'][0]['type'], 'chime.Repaired')
        self.assertEqual(done['evolution']['jobs']['resources']['chime.Tools']['materials'], 10)
