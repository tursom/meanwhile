"""Native subjective visibility is part of the immutable publication, not a host cache."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from native_db import NativeDB
from runtime.subjective_patch import SubjectivePatchApplier, index, root
import state
from test_recall_pages import turn
import timeline

from .test_subjective_patch import encode


GRAPH = root('anna', 1) + 'graph'
GATE = '@engine/visibility/anna/1'


class VisibilityTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'visibility.sqlite'
        self.connect('rwc')
        timeline.start(self.db, state.initial(seed=19), layered_recall=True)
        self.api.enable('main', 'anna')

    def connect(self, mode='rw'):
        self.db = NativeDB(self.path, mode)
        self.addCleanup(self.db.close)
        self.api = SubjectivePatchApplier(self.db, grant=lambda *_: 'epoch', encode=encode)

    def records(self, branch='main'):
        head = self.db.info()['branches'][branch]['head']
        return self.db._call('private_batch', node=head, keys=[GRAPH, GATE])

    def submit(self, session, **operations):
        return self.api.submit('main', session.registry.token, dict(operations=operations))

    def create(self, count=1):
        _, session = self.api.open('main', 'anna')
        return self.submit(session, create=[dict(ref=f'$a{i}', kind='subjective.Thought',
                                                content='隐瞒', cues=['old']) for i in range(count)])

    def test_enable_revision_downgrade_reopen_and_undo(self):
        self.assertEqual(self.records()[GATE], dict(versions=[], tiers=[], vivid=[]))
        self.db.fork('original', self.create()['node'])
        self.assertEqual(self.records()[GATE], dict(versions=[1], tiers=['vivid'], vivid=[1]))
        _, session = self.api.open('main', 'anna')
        row, = session.query_recall({'cue': 'old'})['rows']
        self.submit(session, revise=[dict(target=row['ref'], content='保密', cues=['new'])])
        revised = self.records()
        self.assertEqual(revised[GATE], dict(versions=[2], tiers=['vivid'], vivid=[1]))
        _, session = self.api.open('main', 'anna')
        for query in ({'cue': 'old'}, {'semantic': '遮掩'}):
            self.assertFalse(session.query_recall(query)['rows'])
        row, = session.query_recall({'cue': 'new'})['rows']
        self.submit(session, fade=[dict(target=row['ref'], target_tier='gist')])
        self.db.close()
        self.connect()
        self.assertEqual(self.records()[GATE], dict(versions=[3], tiers=['gist'], vivid=[0]))
        self.assertEqual(self.records()[GRAPH]['index'], dict(cues={}, vectors={}))
        _, session = self.api.open('main', 'anna')
        for query in ({'cue': 'new'}, {'semantic': '保密'}):
            self.assertFalse(session.query_recall(query)['rows'])
        self.db.undo('main', self.db.info()['branches']['main'])
        self.assertEqual(self.records(), revised)
        _, restored = self.api.open('main', 'anna')
        self.assertEqual(restored.query_recall({'semantic': '保密'})['rows'][0]['text'], '保密')
        self.assertEqual(self.records('original')[GATE]['versions'], [1])

    def test_unsigned_word_boundary(self):
        self.create(33)
        self.assertEqual(self.records()[GATE], dict(versions=[1] * 33, tiers=['vivid'] * 33,
                                                   vivid=[0xffffffff, 1]))

    def reject(self, session, mutate, **operations):
        settle = self.db._settle
        before = self.db.info(), self.records()

        def tamper(candidate, outcome, preview):
            data = json.loads(outcome)
            mutate(data['private'][GRAPH])
            return settle(candidate, json.dumps(data), preview)

        with patch.object(self.db, '_settle', tamper), self.assertRaisesRegex(ValueError, 'subjective visibility'):
            self.submit(session, **operations)
        self.assertEqual((self.db.info(), self.records()), before)

    def test_forged_index_and_version_fail_atomically(self):
        self.create()
        old = self.records()[GRAPH]['index']
        _, session = self.api.open('main', 'anna')
        row, = session.query_recall({'cue': 'old'})['rows']
        revise = [dict(target=row['ref'], content='保密', cues=['new'])]
        fade = [dict(target=row['ref'], target_tier='gist')]
        for name in ('cues', 'vectors'):
            def stale(graph):
                graph['index'][name] = old[name]

            with self.subTest(index=name):
                self.reject(session, stale, revise=revise)
                self.reject(session, stale, fade=fade)

        def skip(graph):
            graph['nodes']['n0']['version'] += 1
            index(graph, 'anna', 1, encode)

        self.reject(session, skip, revise=revise)
        self.reject(session, lambda g: g['nodes']['n0'].update(content='changed'))
        self.reject(session, lambda g: g['index']['vectors']['n0'].update(values=[1, 1, 1]))
        self.reject(session, lambda g: g['index']['cues'].update(forged=old['cues']['old']))
        self.submit(session, fade=fade)

        def revive(graph):
            graph['nodes']['n0'].update(version=3, tier='vivid', content='隐瞒', cues=['old'])
            index(graph, 'anna', 1, encode)

        _, session = self.api.open('main', 'anna')
        self.reject(session, revive)

    def test_ordinary_publication_cannot_edit_bitmaps(self):
        before = self.db.info()
        settle = self.db._settle

        def tamper(candidate, outcome, preview):
            data = json.loads(outcome)
            mutate(data['private'])
            return settle(candidate, json.dumps(data), preview)

        # Local play rejects all private writes before the visibility hook.
        with patch.object(self.db, '_local_play', return_value=False), patch.object(self.db, '_settle', tamper):
            for mutate in (lambda p: p.pop(GATE), lambda p: p[GATE].update(vivid=[1]),
                           lambda p: p.update({'@engine/visibility/other/1': p[GATE]})):
                with self.assertRaisesRegex(ValueError, 'subjective visibility'):
                    timeline.play(self.db, turn(minutes=0))
                self.assertEqual(self.db.info(), before)
