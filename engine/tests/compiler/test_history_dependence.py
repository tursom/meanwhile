"""One choice rule, two local histories. No replay or actor-state edits."""

from contextlib import closing
import unittest
from unittest.mock import patch

from compiler.candidates import CandidatePlan
from domains import recognition, retained
from native_db import temporary
from runtime import candidates, game
from runtime.reducers import reduce_values
import state
from test_native_facts import say
from test_recall_pages import turn
import timeline

from .lifecycle_reference import DAY, Meter, Reading


# Experimental policy: prefer another sample until three independent days.
CHOICE = CandidatePlan(
    max_frames=1,
    slots=[dict(id='days', kind='Integer', min=1, max=1080)],
    rules=[dict(kind='routine', when='days > 0', score='days', priority=0, emit=[], basis=[]),
           dict(kind='probe', when='days > 0', score=2, priority=1, emit=[], basis=[])])


def choose(daily, today):
    # Same 36 calendar buckets as retained.impressions. The caller establishes
    # a fresh opportunity; the aggregate alone cannot distinguish today's turns.
    first = max(0, today // 30 - 35) * 30
    if daily.get(today, 0) <= 0:
        return None
    days = reduce_values('sum', [1 for day, value in daily.items() if first <= day <= today and value > 0])
    winner, = candidates.select(CHOICE, [dict(days=days)], complete=True, limit=1)['rows']
    return winner['kind']


def response(view, who):
    if who == view.hot['controlled_id']:
        raise ValueError('player choice')
    root = game._root(view.hot, who)
    local = retained.local(view, root)
    # Fixture: a single current utterance and one visible counterpart.
    current = [s for s in local['active'].values() if s['turn'] == view.hot['tracking']['turn']]
    if len(current) != 1 or not current[0]['detail']:
        return None
    marks = recognition.marks(view.full(), who)
    if len(marks) != 1:
        return None
    feature, = marks.values()
    proxy = (view.get(root + 'recognition/visual/1') or {}).get(feature)
    if proxy is None or current[0].get('visual') != proxy or current[0].get('precision') != 'clear':
        return None
    daily = {int(day): count for day, count in local['days'][str(proxy)].items()}
    return choose(daily, view.now // DAY)


class HistoryDependenceTest(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(temporary()))
        timeline.start(self.db, state.initial(seed=19), layered_recall=True)
        for branch in ('apart', 'different'):
            timeline.mark(self.db, branch, 0, branch=True, activate=False)

    def encounter(self, branch, *, today=800):
        def play(days, *actions):
            return timeline.play(self.db, turn(*actions, minutes=days * DAY), branch=branch)

        gap = int(branch != 'main')
        play(0, say(words='晚风。' if branch == 'different' else '早安。'))
        play(gap, say(words='明天见。'))
        quiet = timeline.local_reader(self.db, play(today - gap))
        self.assertFalse(retained.local(quiet, game._root(quiet.hot, 'anna'))['active'])
        self.assertEqual(quiet.memories('anna'), [])
        self.assertIsNone(response(quiet, 'anna'))
        node = play(0, say(words='你好，今天有甜品吗？'))
        evidence = timeline.local_reader(self.db, node).cognition('anna', 5)
        self.assertEqual(len(evidence['memories']), 1)
        self.assertEqual(evidence['relevant_memories'], [])
        return node, evidence

    def decide(self, node):
        before = self.db.info()
        view = timeline.local_reader(self.db, node)
        root = game._root(view.hot, 'anna')
        call = self.db._call

        def limited(op, **args):
            self.assertEqual(op, 'private_batch')
            self.assertEqual(args['node'], node)
            self.assertLessEqual(set(args['keys']), {root + 'retained/1', root + 'recognition/visual/1'})
            return call(op, **args)

        with patch.object(self.db, '_call', limited):
            choice = response(view, 'anna')
            self.assertEqual(response(view, 'anna'), choice)
        self.assertEqual(before, self.db.info())
        return choice

    def test_history_changes_a_real_reply_after_loss(self):
        encounters = {b: self.encounter(b) for b in ('main', 'apart', 'different')}
        replies = {'routine': '你好，想看看哪种甜品？', 'probe': '你好，怎么称呼你？'}
        results = {}
        for branch, (node, evidence) in encounters.items():
            choice = self.decide(node)
            self.assertEqual(bool(evidence['impressions']['rows']), choice == 'routine')
            action = dict(say(words=replies[choice]), roles=dict(actor='character:anna', room='scene:street'))
            after = timeline.play(self.db, turn(action, minutes=0), branch=branch)
            heard, = timeline.local_reader(self.db, after).memories('tursom', 1)
            self.assertIn(replies[choice], heard['summary'])
            results[branch] = choice, heard['summary']
        self.assertEqual(encounters['main'][1]['memories'], encounters['apart'][1]['memories'])
        self.assertEqual(encounters['apart'][1], encounters['different'][1])
        self.assertEqual(results['main'][0], 'probe')
        self.assertEqual(results['apart'][0], 'routine')
        self.assertEqual(results['apart'], results['different'])
        self.assertNotEqual(results['main'][1], results['apart'][1])

    def test_same_day_without_a_new_signal_does_not_retrigger(self):
        node, _ = self.encounter('apart')
        self.assertEqual(self.decide(node), 'routine')
        quiet = timeline.play(self.db, turn(minutes=0), branch='apart')
        view = timeline.local_reader(self.db, quiet)
        self.assertTrue(view.cognition('anna', 5)['impressions']['rows'])
        self.assertIsNone(self.decide(quiet))

    def test_expired_aggregate_no_longer_separates_the_branches(self):
        for branch in ('main', 'apart'):
            node, evidence = self.encounter(branch, today=1100)
            self.assertFalse(evidence['impressions']['rows'])
            self.assertEqual(self.decide(node), 'probe')
            with self.assertRaisesRegex(ValueError, 'player choice'):
                response(timeline.local_reader(self.db, node), 'tursom')

    def test_meter_changes_its_sampling_after_detail_expiry(self):
        start = Meter(retain_histogram=False).step([Reading('a', 0, 7)])
        results = []
        for gap in (0, 1):
            meter = start.step([Reading('b', gap, 7)], drop_details=True)
            self.assertFalse(meter.details)
            meter = meter.step([Reading('current', 800, 7)])
            self.assertEqual(meter.view(800)['total'], 7)
            choice = choose({day: total for day, (total, _) in meter.daily.items()}, 800)
            if choice == 'probe':
                meter = meter.step([Reading('check', 800, 7)])
            results.append((choice, meter.view(800)['total']))
        self.assertEqual(results, [('probe', 14), ('routine', 7)])
