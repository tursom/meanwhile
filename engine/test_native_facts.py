"""Actual execution-time evidence, without reading or modifying a game slot."""

import unittest
from unittest.mock import patch

from domains.speech import say_transform
from native_facts import NativeFacts
import native_simulation
import state
from test_scheduling import light
from test_simulation import task
from native_db import temporary
import timeline


def street():
    root = state.initial(seed=1)
    for person in root['characters'].values():
        person['gaze'] = None
    root['characters']['anna']['spatial']['scene'] = 'entrance'
    root['passages']['front']['door'] = 'open'
    root['rewrites']['transforms']['speech.Say'] = say_transform()
    return root


def say(key='say', words='我叫安娜。'):
    return dict(id=key, type='speech.Say', roles=dict(actor='character:tursom', room='scene:street'),
                params=dict(words=words))


def close():
    return dict(id='close', type='spatial.SetDoor', roles=dict(actor='character:tursom'),
                params=dict(passage='front', door='closed'))


def recorded_play(db, draft, trace):
    # Attach the probe to the actual settlement, after simulation truncates the draft.
    settle = native_simulation.settle

    def record(*args, **kwargs):
        kwargs['recorder'] = trace
        return settle(*args, **kwargs)

    with patch.object(native_simulation, 'settle', record):
        return timeline.play(db, draft)


class NativeFactsTest(unittest.TestCase):
    def test_limited_sight_does_not_identify_an_audible_speaker(self):
        from domains.speech import observe
        root = street()
        root['characters']['anna']['spatial']['scene'] = 'street'
        outcome = dict(say(), at=0)
        outcome['roles']['actor'] = 'character:anna'
        self.assertEqual(observe(root, outcome)['tursom']['display_speaker'], 'anna')
        for sight in ('reduced', 'blocked'):
            root['components']['character:tursom']['play.SensoryDeprivation'] = {'sight': sight}
            item = observe(root, outcome)['tursom']
            self.assertEqual(item['precision'], 'clear')
            self.assertNotIn('display_speaker', item)

    def test_point_lifetime_and_detached_evidence(self):
        points = []
        def sample(point, kind, value):
            points.append(point)
            value['outcome']['params'].clear()
            return point.sound('tursom', 'anna')

        recorder = NativeFacts(sample)
        turn = dict(input='测试', narration='测试', minutes=1, actions=[say(), close(), say('again')])
        after = state.advance(street(), turn, recorder=recorder)
        self.assertEqual([r['id'] for r in recorder.rows], ['say', 'close', 'again'])
        self.assertEqual([r['value']['intensity'] for r in recorder.rows], [0.8, 0.35, 0.35])
        self.assertEqual(after['turn']['outcomes'][0]['params'], say()['params'])
        for point in points:
            with self.assertRaisesRegex(RuntimeError, 'expired'):
                point.sound('tursom', 'anna')

    def test_timer_order_and_environment_patch_are_not_end_state_diff(self):
        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, state.initial('春节'))
        timeline.play(db, dict(minutes=0, input='灯', narration='灯', schedule=[light(), light(6, '暗')]))
        trace = NativeFacts(lambda point, kind, value: value)
        draft = dict(minutes=7, input='等', narration='等', changes={'scenes': {'bedroom': {
            'environment': {'humidity': 77}}}})
        head = recorded_play(db, draft, trace)
        self.assertEqual([(r['kind'], r['at']) for r in trace.rows],
                         [('scene_task', 5), ('scene_task', 6), ('environment', 7)])
        self.assertEqual([r['value']['write']['after'] for r in trace.rows[:2]], ['亮', '暗'])
        self.assertEqual(trace.rows[-1]['value']['field'], 'humidity')
        self.assertNotIn('native_fact', str(timeline.load(db, head)['turn']))
        repeated = NativeFacts(lambda point, kind, value: value)
        recorded_play(db, draft, repeated)
        self.assertEqual(repeated.rows, [])

    def test_dialogue_and_raw_input_are_not_occurrences(self):
        trace = NativeFacts(lambda point, kind, value: value)
        state.advance(street(), dict(input='我叫安娜。', minutes=0, narration=[
            dict(type='narrative.Dialogue', speaker='tursom', text='我叫安娜。')]), recorder=trace)
        self.assertEqual(trace.rows, [])

    def test_interruption_captures_only_the_executed_prefix(self):
        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, street())
        timeline.play(db, dict(input='等', narration='等', minutes=0, schedule=[light(2), light(7, '暗')],
                               simulation={'schedule': [task('wake', 5, requires_player_decision=True)]}))
        trace = NativeFacts(lambda point, kind, value: value)
        head = recorded_play(db, dict(input='等', narration='等', minutes=10, actions=[say()]), trace)
        self.assertEqual(timeline.reader(db, head).now, 5)
        self.assertEqual([(row['kind'], row['at']) for row in trace.rows], [('scene_task', 2)])
        self.assertEqual(timeline.load(db, head)['turn']['outcomes'], [])
