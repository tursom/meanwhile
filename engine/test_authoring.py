import argparse
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import unittest

import authoring
from projection import panel
import scenes
import state
import story
import timeline


def draft(*ops):
    return {'intent': '给箱子添加一个独立状态', 'operations': list(ops)}


def status(key='luck', target='item:suitcase', **fields):
    return {'op': 'status', 'id': key, 'target': target, 'label': '幸运', 'value': 50, **fields}


def play(data, minutes=1, **edits):
    return state.advance(data, {'input': '看看', 'narration': '静悄悄的。', 'minutes': minutes, **edits})


class Authoring(unittest.TestCase):
    def setUp(self):
        self.start = state.initial()

    def test_status_and_permission_boundary(self):
        a = authoring.apply(self.start, draft(status(policy='immutable'), status('b', policy='normal')))
        self.assertNotIn('author', self.start)
        for edit in [{'changes': {'author': {}}}, {'author': True}, {'status_values': {'luck': 1}},
                     {'status_values': {'b': '字符串'}}, {'status_values': {'new': 1}}]:
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                play(a, **edit)
        with self.assertRaises(ValueError):
            authoring.apply(a, draft({'op': 'remove_status', 'id': 'luck'}))
        b = play(a, status_values={'b': 2})
        self.assertEqual(b['author']['statuses']['b']['value'], 2)
        c = authoring.apply(b, draft({'op': 'policy', 'id': 'luck', 'policy': 'author_only'},
                                     {'op': 'remove_status', 'id': 'luck'}))
        self.assertNotIn('luck', c['author']['statuses'])

    def test_visibility_and_nested_expiry(self):
        a = authoring.apply(self.start, draft(status(target='character:anna', audience='self', turns=2),
                                               status('child', 'status:luck', audience='public')))
        b = authoring.apply(a, draft({'op': 'mode', 'enabled': True}))
        self.assertEqual(b['tracking'], self.start['tracking'])
        self.assertEqual(b['memory'], self.start['memory'])
        self.assertEqual(b['world'], self.start['world'])
        self.assertEqual(len(scenes.view(b, 'anna')['statuses']), 2)
        self.assertFalse(scenes.view(b, 'tursom')['statuses'])
        self.assertFalse(any(row['key'].startswith('status:') for row in panel(b)))
        b = play(b, 0)
        self.assertEqual(len(b['author']['statuses']), 2)
        self.assertFalse(play(b, 0)['author']['statuses'])

    def test_stacking_and_bad_targets(self):
        a = authoring.apply(self.start, draft(status(minutes=3), status('door', 'passage:front'),
                                               status('relation', 'relationship:anna->tursom')))
        b = authoring.apply(play(a, 2), draft(status(minutes=2, stacking='stack')))
        self.assertEqual(b['author']['statuses']['luck']['stacks'], 2)
        self.assertNotIn('luck', play(b, 2)['author']['statuses'])
        for op in [status(), status('c', 'item:ghost'), status('c', 'status:c'), status('c', min=51),
                   status('c', extra='x'), status('c', minutes=1, turns=1)]:
            with self.subTest(op=op), self.assertRaises(ValueError):
                authoring.apply(a, draft(op))

    def test_rules_and_guarded_writes(self):
        a = authoring.apply(self.start, draft(status(policy='rule_only', max=51), {
            'op': 'rule', 'id': 'hourly', 'when': {'kind': 'every', 'minutes': 60},
            'effect': {'op': 'add', 'target': 'status:luck', 'field': 'value', 'value': 1}},
            {'op': 'rule', 'id': 'tireless', 'when': {'kind': 'turn'},
             'effect': {'op': 'prevent_decrease', 'target': 'character:anna', 'field': 'body.stamina.current'}}))
        b = play(a, 61, changes={'characters': {'anna': {'body': {'stamina': {'current': 1}}}}})
        self.assertEqual(b['author']['statuses']['luck']['value'], 51)
        self.assertEqual(b['characters']['anna']['body']['stamina'], a['characters']['anna']['body']['stamina'])
        self.assertEqual(b['characters']['anna']['body']['satiety'], a['characters']['anna']['body']['satiety'] - 5)
        c = play(b, 59)
        self.assertEqual(c['author']['statuses']['luck']['value'], 51)
        self.assertEqual(c['author']['rules']['hourly']['fault'], 'rejected')

    def test_native_locks_and_restricted_paths(self):
        target = {'target': 'character:anna', 'field': 'body.satiety'}
        a = authoring.apply(self.start, draft({'op': 'set', **target, 'value': 80},
                                               {'op': 'lock', **target, 'id': 's', 'policy': 'immutable'}))
        with self.assertRaises(ValueError):
            play(a, changes={'characters': {'anna': {'body': {'satiety': 70}}}})
        for field, value in [('cash', 99), ('spatial.scene', 'kitchen'), ('profile.identity.name', 'X'),
                             ('body.satiety', 60), ('body.hydration', 101)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                authoring.apply(a, draft({'op': 'set', **target, 'field': field, 'value': value}))
        b = authoring.apply(a, draft({'op': 'unlock', 'id': 's'}, {'op': 'set', **target, 'value': 60}))
        self.assertEqual(b['characters']['anna']['body']['satiety'], 60)

    def test_component_and_new_type(self):
        a = authoring.apply(self.start, draft({'op': 'define', 'definitions': {
            'properties': {'local.power': {'type': 'core.Integer', 'label': '电量'}},
            'components': {'local.Battery': {'properties': {'charge': 'local.power'}}}}},
            {'op': 'component', 'target': 'passage:front', 'component': 'local.Battery', 'values': {'charge': 3}},
            {'op': 'set', 'target': 'passage:front', 'field': 'local.Battery.charge', 'value': 5}))
        self.assertEqual(a['components']['passage:front']['local.Battery']['charge'], 5)
        self.assertNotIn('local.Battery', self.start['definitions']['components'])

    def test_target_survives_collection_until_status_expires(self):
        s = play(self.start, changes={'items': {'token': {'name': '签', 'lifecycle': {
            'policy': 'temporary', 'turns': 1}}}})
        a = authoring.apply(s, draft(status(target='item:token', turns=2)))
        b = play(a)
        self.assertIn('token', b['items'])
        self.assertNotIn('token', play(b)['items'])

    def test_avatar_outlives_status_incarnation(self):
        a = authoring.apply(self.start, draft(status(turns=1), {
            'op': 'embody', 'id': 'echo', 'target': 'status:luck', 'control': True}))
        b = play(a)
        self.assertIsNone(b['author']['avatars']['echo'])
        self.assertEqual(b['controlled_id'], 'echo')
        c = authoring.apply(b, draft(status()))
        self.assertIsNone(c['author']['avatars']['echo'])


class Timeline(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        timeline.schema(self.db)
        timeline.start(self.db, state.initial())
        self.root = timeline.active(self.db)[1]

    def request(self, action, data=None, receipt=None, branch='main'):
        args = argparse.Namespace(command='author', action=action, limit=10, draft=data,
                                  version=(receipt or {}).get('version'), approval=(receipt or {}).get('approval'))
        result = []
        with self.db:
            story.execute(self.db, Path('test.sqlite'), args, branch=branch, emit=result.append)
        return json.loads(result[0])

    def test_preview_receipt_conflict_history_and_undo(self):
        data = draft(status(), {'op': 'embody', 'id': 'case', 'target': 'item:suitcase', 'control': True},
                     status('soul', 'character:case'))
        timeline.mark(self.db, 'side', self.root, branch=True, activate=False)
        preview = self.request('preview', data)
        self.assertEqual(self.root, timeline.active(self.db)[1])
        self.assertFalse(preview['applied'])
        amended = deepcopy(data)
        amended['operations'][0]['value'] = 51
        for change, branch in [(amended, 'main'), (data, 'side')]:
            with self.assertRaises(story.VersionConflict):
                self.request('apply', change, preview, branch)
        done = self.request('apply', data, preview)
        self.assertTrue(done['applied'])
        self.assertEqual(done['changes'], preview['changes'])
        with self.assertRaises(story.VersionConflict):
            self.request('apply', data, preview)
        self.assertEqual(self.request('history')['history'][0]['operations'], data['operations'])
        self.assertEqual(self.request('history', branch='side')['history'], [])
        self.assertEqual(timeline.window(self.db, done['node'])['controlled_id'], 'case')
        node = timeline.play(self.db, {'input': '等', 'narration': '等。', 'minutes': 1})
        self.assertIn('luck', timeline.load(self.db, node)['author']['statuses'])
        timeline.move(self.db, self.root)
        self.assertNotIn('author', timeline.load(self.db, self.root))
        with self.assertRaises(story.VersionConflict):
            self.request('apply', data, preview)
