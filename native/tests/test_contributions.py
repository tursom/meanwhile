"""Trusted transport tests: actual settlement with duplicate, reordered or replayed frames."""

from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from native_story import Story
from runtime.reducers import record_contributions


def draft(*lines, **extra):
    actions = [dict(id=key, type='speech.Say', roles=dict(actor='character:anna', room='scene:street'),
                    params=dict(words=words)) for key, words in lines]
    return dict(input='听', narration='街灯亮着。', minutes=1, actions=actions, **extra)


def contribution(who, receipt, payload):
    actor = dict(id=who, gen=1)
    return dict(identity=dict(scope=actor, target=actor, slot='observations',
                              source=dict(receipt=f'local{receipt}'), event='observed',
                              rule=dict(id='local_observation', version=1), site='ingest'), payload=payload)


class ContributionTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'story.mw'
        self.world = self.enterContext(closing(Story(self.path, create=True)))
        self.world.start(seed=19)

    def private(self, node):
        return self.world._call('read', node=node, section='private')

    def play(self, turn, transport=None, *, preview=False, branch='main'):
        # Exercise the same Rust guard as a real host. Only the host-side message is varied.
        finish = self.world._finish

        def stage(candidate, after, private, result, preview, guard, journal, validate_prefix=None):
            if transport:
                transport(journal['deliveries'])
            return finish(candidate, after, private, result, preview, guard, journal, validate_prefix)

        pos = self.world.info()['branches'][branch]
        with patch.object(self.world, '_finish', side_effect=stage):
            return self.world.play(turn, branch=branch, expected=pos, request_id=uuid4().hex, preview=preview)

    def test_listener_cannot_claim_the_speakers_own_visual_account(self):
        def forged(frames):
            frames[0]['audience']['tursom']['precision'] = 'self'

        before = self.world.info()
        for preview in (True, False):
            with self.assertRaisesRegex(ValueError, 'speech subject is not the speaker'):
                self.play(draft(('a', '你好')), forged, preview=preview)
        self.assertEqual(self.world.info(), before)

    def test_ordered_first_deliveries_against_python_reference(self):
        turn = draft(('a', '房租一'), ('b', '房租二'), ('c', '房租三'))
        order = [0, 2, 1, 0]

        def transport(frames):
            frames[:] = [deepcopy(frames[i]) for i in order]
            frames[-1]['audience']['tursom'].update(display_speaker='reader', address='different')

        baseline = self.world.info()
        self.play(turn, transport, preview=True)
        self.assertEqual(self.world.info(), baseline)
        self.play(turn, transport)
        rows = self.private(1)
        for who in ('anna', 'tursom'):
            root = f'@scope/actors/{who}/1/'
            tickets = {}
            records = [contribution(who, tickets.setdefault(i, len(tickets)), turn['actions'][i]['params']['words'])
                       for i in order]
            reference = record_contributions({}, records)
            prefix = root + 'contributions/1/'
            ledger = {k[len(prefix):]: v for k, v in rows.items() if k.startswith(prefix)}
            self.assertEqual(ledger.keys(), reference['accepted'].keys())
            self.assertEqual(rows[root + 'observations/next'], 3)
            self.assertEqual(rows[root + 'cues/1/next'], 3)
            self.assertEqual(rows[root + 'cues/1/topic/1/0'], [0, 1, 2])
            self.assertEqual(len([k for k in rows if k.startswith(f'@scope/ingress/{who}/1/')]), 3)
            for key, words in reference['state'].items():
                self.assertIn(words, rows[root + f'observations/rows/{ledger[key]:020}']['summary'])
            self.assertEqual([m['event'] for m in self.world.memories(1, who)], ['spoken_0', 'spoken_1', 'spoken_2'])

    def test_conflict_aborts_the_entire_candidate(self):
        turn = draft(('a', '房租'), ('b', '新话'))
        baseline = self.world.info()
        for field, value in [('words', '改写'), ('visual_mark', '陌生标记'), ('context_cues', {'topic/1': ['留学']})]:
            def conflict(frames):
                frames.append(deepcopy(frames[0]))
                frames[-1]['audience']['tursom'][field] = value

            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'conflicting contribution'):
                self.play(turn, conflict)
            self.assertEqual(self.world.info(), baseline)
        with self.assertRaisesRegex(ValueError, 'conflicting contribution'):
            record_contributions({}, [contribution('tursom', 0, '房租'), contribution('tursom', 1, '新话'),
                                      contribution('tursom', 0, '改写')])
        self.play(turn)
        self.assertEqual(self.private(1)['@scope/actors/tursom/1/observations/next'], 2)

    def test_replay_after_rehearsal_and_reopen_does_not_swallow_new_delivery(self):
        original = []
        turn = draft(('a', '房租'), graph=dict(events={'quote': dict(summary='客观记录')},
                                             event_sources={'quote': 'a'}))
        self.play(turn, lambda frames: original.extend(deepcopy(frames)))
        original[0]['source'] = dict(event=self.private(1)['events/quote'][0])
        self.play(draft(graph=dict(recall={'tursom': 'spoken_0'})))
        self.world.close()
        self.world = self.enterContext(closing(Story(self.path)))
        before = self.private(2)
        self.world.fork('other', 2)
        self.play(draft(('a', '房租')), lambda frames: frames.insert(0, original[0]))
        root = '@scope/actors/tursom/1/'
        first = root + 'observations/rows/' + '0' * 20
        self.assertEqual(before[first]['strengthened_turn'], 2)
        self.assertEqual(self.private(3)[first], before[first])
        self.assertEqual(self.private(3)[root + 'cues/1/topic/1/0'], [0, 1])
        self.assertEqual([m['event'] for m in self.world.memories(3, 'tursom')], ['spoken_0', 'spoken_1'])
        self.play(draft(), lambda frames: frames.extend(original), branch='other')
        self.assertEqual(self.private(4), before)

    def test_replay_cannot_grant_new_audience_or_unknown_source(self):
        saved = []

        def speaker_only(frames):
            saved.extend(deepcopy(frames))
            del frames[0]['audience']['tursom']

        self.play(draft(('a', '你好'), graph=dict(events={'q': dict(summary='问好')},
                                               event_sources={'q': 'a'})), speaker_only)
        before = self.world.info()
        for seq in (self.private(1)['events/q'][0], 9999):
            saved[0]['source'] = dict(event=seq)
            with self.assertRaises(ValueError):
                self.play(draft(), lambda frames: frames.extend(saved))
            self.assertEqual(self.world.info(), before)
        self.assertFalse(self.world.memories(1, 'tursom'))

    def test_old_format_upgrades_only_on_accepted_delivery(self):
        with closing(Story()) as old:
            records = self.private(0)
            records['@scope/manifest'] = 'meanwhile.scopes/2'
            old._call('start', save_id=uuid4().hex, state=self.world.read(0), private=records,
                      summary={'step': 0, 'story': 'old-town'})
            self.world = old
            self.play(draft())
            self.assertEqual(self.private(1)['@scope/manifest'], 'meanwhile.scopes/2')
            self.play(draft(('a', '你好')))
            self.assertEqual(self.private(2)['@scope/manifest'], 'meanwhile.scopes/3')
            self.assertEqual(self.private(0), records)

    def test_host_cannot_edit_receipts_proxies_or_payloads(self):
        self.play(draft(('a', '房租')))
        before = self.world.info()
        rows = self.private(1)
        root = '@scope/actors/tursom/1/'
        for prefix in ('@scope/ingress/', root + 'contributions/', root + 'observations/rows/',
                       root + 'observations/next', root + 'recognition/', root + 'cues/'):
            key = next(k for k in rows if k.startswith(prefix))
            candidate, frame = self.world._begin('play', draft(), branch='main',
                                                 expected=before['branches']['main'], request_id=uuid4().hex)
            after = frame['state']
            after['step'] += 1
            del frame['private'][key]
            with self.subTest(prefix=prefix), self.assertRaisesRegex(ValueError, 'engine-owned'):
                self.world._finish(candidate, after, frame['private'], {}, False,
                                   journal=dict(channel=[1, 1], events=[], deliveries=[]))
        self.assertEqual(self.world.info(), before)
        self.assertEqual(self.private(1), rows)
