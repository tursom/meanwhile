"""Ordinary /5 story turns, including the boundary between storage and projection."""

from contextlib import closing
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from domains import recognition, retained
from native_db import temporary
from runtime import game
import state
import story
from test_recall_pages import ROOT, turn
from test_recognition import say
from tests.compiler.lifecycle_reference import DAY, Listener, Recall, Speech
import timeline


WHO = 'tursom'
WORDS = '我答应交房租8731元。'


def line(i=0, words=WORDS):
    return dict(say(i), params=dict(words=words))


class LayeredTest(unittest.TestCase):
    def start(self, facts=None, *, layered=True):
        self.db = self.enterContext(closing(temporary()))
        timeline.start(self.db, facts or state.initial(seed=19), layered_recall=layered, indexed_recall=not layered)

    def play(self, *actions, days=0, **updates):
        node = timeline.play(self.db, turn(*actions, minutes=days * DAY, **updates))
        return timeline.local_reader(self.db, node)

    def context(self, *args):
        command = story.command_parser().parse_args(['context', *args])
        lines = []
        meta = story.execute(self.db, Path('trial.sqlite'), command,
                             emit=lambda *parts: lines.append(' '.join(map(str, parts))))
        return meta, lines

    def test_policy_mismatch_stops_reads_and_writes_before_rules_but_not_replay(self):
        self.start()
        opts = dict(branch='main', expected=self.db.info()['branches']['main'], request_id='old')
        first = self.db.play(turn(line()), **opts)
        before = self.db.info()
        policy = dict(retained.policy(), gists=0)
        with patch.object(retained, 'policy', return_value=policy), patch('native_simulation.settle', side_effect=AssertionError):
            for reader in (timeline.local_reader, timeline.reader):
                with self.assertRaisesRegex(ValueError, '策略'):
                    reader(self.db, 1)
            for preview in (True, False):
                for draft in (turn(), turn(graph=dict(recall={WHO: 'spoken_0'}))):
                    with self.assertRaisesRegex(ValueError, '策略'):
                        self.db.play(draft, branch='main', expected=before['branches']['main'], request_id='new', preview=preview)
            self.assertEqual(self.db.play(turn(line()), **opts)['result'], first['result'])
        self.assertEqual(before, self.db.info())
        self.assertIsNone(self.db.receipt('new'))

    def test_one_forecast_and_no_original_quotes_for_gist_only_query(self):
        from domains import experience
        from worldgraph import WorldGraph
        self.start()
        self.play(*(line(i) for i in range(12)))
        view = self.play(days=248)
        with patch.object(self.db, '_call', wraps=self.db._call) as calls, patch.object(
                experience, '_native', wraps=experience._native) as native:
            result = view.cognition(WHO, 5)
            self.assertEqual(sum(c.args[0] == 'retained_projection' for c in native.call_args_list), 1)
            self.assertFalse(any('/observations/rows/' in key for call in calls.call_args_list
                                 for key in call.kwargs.get('keys', ())))
        self.assertTrue(result['relevant_memories'])
        self.assertNotIn('8731', str(result))
        self.assertFalse(hasattr(WorldGraph, 'memories'))
        self.assertEqual([m['summary'] for m in result['memories']], ['听人提过房租。'] * 5)
        # Old /5 slots have neither the speech role nor the local proxy in the stub.
        legacy = timeline.reader(self.db, 2)
        for slot in legacy._private[ROOT + 'retained/1']['active'].values():
            slot.pop('precision')
            slot.pop('visual')
        self.assertEqual(legacy.cognition(WHO, 5), result)
        view.now = 568 * DAY
        self.assertFalse(view.cognition(WHO)['memories'])

    def test_rehearsal_and_first_delivery_share_only_one_new_day_contribution(self):
        self.start()
        self.play(line())
        view = self.play(line(1), days=248, graph=dict(recall={WHO: 'spoken_0'}))
        local = retained.local(view, ROOT)
        self.assertEqual(local['days'], {'0': {'0': 1, '248': 1}})
        self.assertFalse(local['active']['0']['detail'])
        self.assertTrue(local['active']['1']['detail'])
        self.assertEqual([m['fidelity'] for m in view.memories(WHO)], ['gist', 'verbatim'])

    def test_exact_boundaries_both_subjects_and_no_revival(self):
        self.start()
        view = self.play(line())
        ref = Listener(WHO).step(0, [Speech('v', 0, 'clear', WORDS, 'p', '房租')])
        for day in (247, 248, 567, 568, 799, 800):
            view.now = day * DAY
            self.assertEqual(view.memories(WHO), ref.view(view.now)['memories'])
        self.assertEqual(view.memories('anna'), [])
        self.assertIn(WORDS, self.db.memories(1, WHO)[0]['summary'])
        next_view = self.play(days=248, graph=dict(recall={WHO: 'spoken_0'}))
        ref = ref.step(248 * DAY, [Recall(0)])
        self.assertEqual(next_view.memories(WHO), ref.view(ref.now)['memories'])
        self.assertEqual(next_view.memories('anna')[0]['summary'], '我提过房租。')
        self.assertEqual(next_view.get(ROOT + 'retained/1')['active']['0']['base'], 89)
        self.assertNotIn('8731', str(self.context()[1]))
        fresh = self.play(line(1, '普通闲聊。'))
        fresh.now += 248 * DAY
        self.assertEqual([m['summary'] for m in fresh.memories(WHO)], ['听人提过房租。'])
        with self.assertRaises(ValueError):
            self.play(days=248, graph=dict(recall={WHO: 'spoken_1'}))
        self.assertEqual(timeline.active(self.db)[1], 3)
        self.start(layered=False)
        legacy = self.play(line())
        legacy.now = 248 * DAY
        self.assertIn(WORDS, legacy.memories(WHO)[0]['summary'])
        self.assertNotIn('impressions', legacy.cognition(WHO))

    def test_capacity_early_loss_and_forecast_matches_commit(self):
        self.start()
        for _ in range(13):
            view = self.play(*(line(i) for i in range(32)))
        at = retained.local(view, ROOT)
        self.assertEqual(len(at['active']), 384)
        self.assertEqual(sum(v['detail'] for v in at['active'].values()), 128)
        self.assertFalse(view.cognition(WHO)['impressions']['rows'])
        self.assertEqual(at['days'], {'0': {'0': 416}})
        before = self.db.info()
        with self.assertRaises(ValueError):
            self.play(graph=dict(recall={WHO: 'spoken_0'}))
        view.now = 248 * DAY
        remaining = retained.local(view, ROOT)['active']
        self.assertEqual(set(map(int, remaining)), set(range(160, 416)))
        self.assertFalse(any(v['detail'] for v in remaining.values()))
        projected = view.cognition(WHO, 5)
        self.assertNotIn('8731', str(projected))
        with self.assertRaises(ValueError):
            self.play(days=248, graph=dict(recall={WHO: 'spoken_159'}))
        self.assertEqual(self.db.info(), before)
        exact = self.play(days=248)
        self.assertEqual(exact.cognition(WHO, 5), projected)
        recent = set()
        game.memories(exact, WHO, 5, selected=recent, indexed=False)
        features = {'visual/1': recognition.marks(exact.full(), WHO).values()}
        reference = game.relevant(exact, WHO, features, recent, indexed=False)
        self.assertEqual(reference['relevant_memories'], projected['relevant_memories'])
        self.assertEqual([m['event'] for m in reference['relevant_memories']], ['spoken_410', 'spoken_409', 'spoken_408'])
        self.assertEqual(self.play(graph=dict(recall={WHO: 'spoken_160'})).memories(WHO)[0]['fidelity'], 'gist')

    def test_independent_frequency_reunion_and_delta(self):
        self.start()
        self.play(line())
        self.play(line(), days=1)
        before, _ = self.context()
        self.play(line(), days=1)
        meta, delta = self.context('--since', before['cursor'])
        self.assertEqual(meta['mode'], 'delta')
        new = json.loads(delta[-1])['changed']['impressions']['rows']
        away = self.play(routes={'anna': ['cafe']}, days=800)
        self.assertFalse(away.cognition(WHO)['impressions']['rows'])
        first, _ = self.context()
        together = self.play(routes={'anna': ['street']})
        result = together.cognition(WHO)
        self.assertFalse(result['memories'] or result['relevant_memories'])
        self.assertEqual(result['impressions']['rows'][0]['kind'], 'heard_often')
        self.assertNotIn('8731', str(result))
        self.assertFalse(together.cognition('anna')['impressions']['rows'])
        meta, full = self.context('--since', first['cursor'])
        self.assertEqual(meta['mode'], 'full')
        self.assertEqual(next(json.loads(s) for s in full if s.startswith('{"memories":'))['impressions']['rows'], new)
        self.assertEqual(new, result['impressions']['rows'])
        self.assertFalse(self.play(days=278).cognition(WHO)['impressions']['rows'])
        _, gone = self.context('--since', meta['cursor'])
        self.assertEqual(json.loads(gone[-1])['changed']['impressions']['rows'], [])
        timeline.mark(self.db, 'earlier', 3, branch=True)
        self.assertEqual(self.play(days=800).cognition(WHO)['impressions'], result['impressions'])

    def test_no_visual_grant_or_muffled_topic(self):
        facts = state.initial(seed=19)
        facts['characters']['anna']['spatial']['scene'] = 'entrance'
        for person in facts['characters'].values():
            person['gaze'] = None
        self.start(facts)
        for _ in range(3):
            action = line()
            action['roles']['room'] = 'scene:entrance'
            view = self.play(action, days=1)
        self.assertEqual(view.memories(WHO)[0]['summary'], '听到模糊的人声。')
        self.assertEqual(view.memories(WHO)[0]['fidelity'], 'account')
        self.assertNotIn('房租', str(view.get(ROOT + 'retained/1')))
        self.assertEqual(view.get(ROOT + 'retained/1')['days'], {})
        view.now += 248 * DAY
        self.assertEqual(view.memories(WHO), [])

    def test_replay_preview_and_protected_state(self):
        self.start()
        draft = turn(line(), minutes=0)
        opts = dict(branch='main', expected=self.db.info()['branches']['main'], request_id='first')
        trial = self.db.play(draft, preview=True, **opts)
        self.assertFalse(trial['published'])
        self.assertFalse(timeline.local_reader(self.db, 0).get(ROOT + 'retained/1'))
        actual = self.db.play(draft, **opts)
        self.assertEqual(trial['result'], actual['result'])
        self.assertTrue(self.db.play(draft, **opts)['replayed'])
        self.assertEqual(timeline.local_reader(self.db, 1).get(ROOT + 'retained/1')['days'], {'0': {'0': 1}})
        settle = self.db._settle

        def tamper(candidate, encoded, preview):
            outcome = json.loads(encoded)
            outcome['private'][ROOT + 'retained/1']['days'] = {}
            return settle(candidate, json.dumps(outcome), preview)

        with patch.object(self.db, '_local_play', return_value=False), patch.object(self.db, '_settle', tamper):
            with self.assertRaises(ValueError):
                self.play(line())
        self.assertEqual(timeline.active(self.db)[1], 1)
