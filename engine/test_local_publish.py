"""Compare the reduced journal working set with the full candidate protocol."""

from contextlib import closing
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import UUID

from meanwhile_native import ConflictError
from native_db import temporary
from runtime import game
import state
import story
from test_recall_pages import ROOT, turn
from test_recognition import say
from test_spatial_actions import GIVE
import timeline


class LocalPublishTest(unittest.TestCase):
    def setUp(self):
        self.db = self.open()

    def open(self, *, indexed=True):
        db = self.enterContext(closing(temporary()))
        facts = state.initial(seed=19)
        with patch('native_story.uuid.uuid4', return_value=UUID(int=19)):
            timeline.start(db, facts, indexed_recall=indexed)
        return db

    def private(self, db, node):
        return db._call('read', node=node, section='private')

    def test_exact_roots_across_append_correction_rehearsal_and_queue(self):
        reference = self.open()
        self.enterContext(patch.object(reference, '_local_play', return_value=False))
        rent = [dict(say(i), params=dict(words=f'房租和留学{i}')) for i in range(32)]
        events = {'greet': dict(summary='初见', participants=['anna'])}
        change = {'greet': dict(summary='初见', participants=['anna'], witnesses=['tursom'])}
        task = dict(scene='cafe', kind='lighting', after=3, value='灯光变暗')
        for index, draft in enumerate([turn(*rent[:3]), turn(*rent), turn(*rent), turn(GIVE),
                                       turn(graph=dict(events=events)), turn(graph=dict(events=change)),
                                       turn(graph=dict(recall={'tursom': 'spoken_0'})), turn(*rent),
                                       turn(schedule=[task]), turn(say(1)), turn(minutes=3), turn()]):
            opts = dict(branch='main', expected=self.db.info()['branches']['main'], request_id=str(index))
            with self.subTest(step=index):
                actual = self.db.play(draft, **opts)
                self.assertEqual(actual, reference.play(draft, **opts))
                node = actual['result']['node']
                self.assertEqual(self.db.read(node), reference.read(node))
                self.assertEqual(self.private(self.db, node), self.private(reference, node))
                self.assertEqual(timeline.reader(self.db, node).root, timeline.reader(reference, node).root)
                self.assertEqual(self.db.receipt(str(index)), reference.receipt(str(index)))

    def test_header_is_immutable_and_unsupported_inputs_use_full_frame(self):
        db = self.db
        node = timeline.play(db, turn(say(1)))
        expected = db.info()['branches']['main']
        _, frame = db._begin('play', turn(), 'main', expected, 'ordinary')
        self.assertEqual(set(frame['private']), {game.MANIFEST, '$serial', '@scope/unbound/1'})
        for draft in (turn(graph=dict(recall={'tursom': 'spoken_0'})), turn(simulation={}),
                      dict(input='听', minutes=1), dict(protocol='building/1', draft=turn())):
            _, frame = db._begin('play', draft, 'main', expected, 'inspect')
            self.assertEqual(frame['private'], self.private(db, node))
        settle = db._settle

        def inject(candidate, encoded, preview):
            result = json.loads(encoded)
            result['private']['unexpected'] = 42
            return settle(candidate, json.dumps(result), preview)

        with patch.object(db, '_settle', side_effect=inject), self.assertRaisesRegex(ValueError, 'local play'):
            timeline.play(db, turn())
        self.assertEqual(db.info()['branches']['main'], expected)
        old = self.open(indexed=False)
        key = timeline.play(old, turn(say(1)))
        _, frame = old._begin('play', turn(), 'main', old.info()['branches']['main'], 'legacy')
        self.assertEqual(frame['private'], self.private(old, key))
        self.assertNotIn('@scope/unbound/1', frame['private'])

    def test_preview_replay_and_stale_candidate(self):
        db = self.db
        draft = turn(say(0))
        opts = dict(branch='main', expected=db.info()['branches']['main'], request_id='first')
        trial = db.play(draft, preview=True, **opts)
        self.assertIsNone(db.receipt('first'))
        self.assertEqual(timeline.active(db)[1], 0)
        first = db.play(draft, **opts)
        self.assertEqual(first['result'], trial['result'])
        self.assertTrue(db.play(draft, **opts)['replayed'])
        with self.assertRaises(ConflictError):
            db.play(turn(say(2)), **opts)
        timeline.mark(db, 'side', 1, branch=True, activate=False)

        def race(finish):
            timeline.play(db, turn(say(2)), branch='side')
            return finish()

        with self.assertRaises(ConflictError):
            db.play(draft, branch='main', expected=db.info()['branches']['main'], request_id='stale', publish=race)
        self.assertIsNone(db.receipt('stale'))
        self.assertEqual(timeline.active(db)[1], 1)
        self.assertEqual(self.private(db, 1)[ROOT + 'observations/next'], 1)
        self.assertEqual(self.private(db, 2)[ROOT + 'observations/next'], 2)

    def test_ordinary_command_does_not_reload_full_private_for_version_or_receipt(self):
        db, path = self.db, Path('test.sqlite')
        node = timeline.play(db, turn(say(0)))
        version = story.version(path, db, node, db.read(node))
        command = story.command_parser().parse_args(['commit', version])
        command.turn = turn(say(1))
        with patch.object(timeline, 'reader', side_effect=AssertionError('full reader')):
            result = story.execute(db, path, command, emit=lambda *args: None)
        self.assertEqual(result['node'], 2)
        self.assertEqual(result['version'], story.version(path, db, 2, db.read(2)))
