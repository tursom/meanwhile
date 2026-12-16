"""Location queries against disposable branch heads, never the user's saves."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import blocks
import building_locate as locate
from native_db import temporary
import story
import timeline


def action(name, kind, item=None, **params):
    roles = {'actor': 'character:tursom'}
    if item:
        roles['item'] = 'item:' + item
    return dict(id=name, type=kind, roles=roles, params=params)


def refs(result):
    return [r['ref'] for r in result['matches']]


class LocateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = argparse.ArgumentParser()
        cls.parser.add_argument('--slot', dest='name')
        cls.parser.add_argument('--node', type=int)
        locate.add_parser(cls.parser.add_subparsers(dest='query', required=True))
        cls.start = story.initial('春节')

    def setUp(self):
        self.db = temporary()
        self.addCleanup(self.db.close)
        timeline.schema(self.db)
        timeline.start(self.db, self.start)
        self.play(changes={'items': {
            'a': {'name': '雨伞', 'temperature': 0, 'extensions': {
                'color': {'type': 'core.Text', 'value': '蓝', 'label': '颜色', 'audience': 'public', 'remaining_minutes': 3},
                'secret': {'type': 'core.Text', 'value': 'PRIVATE', 'label': '秘密'},
                'link': {'type': 'core.ItemRef', 'value': 'concealed', 'label': '线索', 'audience': 'public'}}},
            'b': {'name': '雨伞', 'location': {'scene': 'kitchen', 'relation': 'at'}},
            'concealed': {'name': '雨伞', 'location': {'target': 'a', 'relation': 'inside'}},
            'under': {'name': '雨伞', 'location': {'scene': 'bedroom', 'relation': 'under', 'anchor': 'bed'}},
            'indirect': {'name': '雨伞', 'location': {'target': 'under', 'relation': 'on'}},
            'mat': {'name': '杯垫', 'location': {'scene': 'kitchen', 'relation': 'at'},
                    'lifecycle': {'policy': 'idle', 'minutes': 5, 'action': 'demote',
                                  'detail': {'scene': 'kitchen', 'key': 'mat', 'text': '一块杯垫'}}}},
            'scenes': {'living_room': {'details': {'stand': '雨伞架'}}}})
        self.db.commit()

    def play(self, *actions, **extra):
        draft = dict(input='PRIVATE', narration='PRIVATE', minutes=1, actions=list(actions))
        return timeline.play(self.db, {**draft, **extra})

    def search(self, *options, branch='main', snapshot=None, version=None):
        before = self.db.info()
        with self.db:
            self.db.begin()
            head = timeline.position(self.db, branch)[1]
            view = timeline.reader(self.db, head)
            token = story.version(Path('test.sqlite'), self.db, head, view.hot, branch=branch)
            args = self.parser.parse_args(['locate', '--version', version or token, *options])
            result = locate.query(view if snapshot is None else snapshot, args, self.db, head, token)
        self.assertEqual(self.db.info(), before)
        self.assertEqual(json.loads(json.dumps(result)), result)
        return result

    def test_paging_and_scope_boundaries(self):
        options = ('--name', '雨伞', '--limit', '1')
        first = self.search(*options)
        self.assertEqual(refs(first), ['item:a'])
        self.assertFalse(first['complete'])
        cursor = first['next_cursor']
        second = self.search(*options, '--cursor', cursor)
        self.assertEqual(refs(second), ['item:b'])
        self.assertFalse(second['complete'])
        last = self.search(*options, '--cursor', second['next_cursor'])
        self.assertEqual(refs(last), ['detail:living_room:stand'])
        self.assertTrue(last['complete'])
        self.assertIsNone(last['next_cursor'])
        for changed in (('--scene', 'kitchen'), ('--exact',), ('--scope', 'observed'), ('--type', 'core.Item')):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, '游标'):
                self.search(*options, *changed, '--cursor', cursor)
        self.assertFalse(self.search('--name', 'no-match')['complete'])
        self.assertTrue(self.search('--name', 'no-match', '--exact')['complete'])
        self.assertFalse(self.search('--scene', 'missing', '--type', 'core.Item')['complete'])
        self.assertEqual(refs(self.search('--name', '雨伞', '--exact')), ['item:a', 'item:b'])
        for term in ['STAND', 'living_room', '伞架']:
            self.assertEqual(refs(self.search('--name', term, '--type', 'core.Details')), ['detail:living_room:stand'])

    def test_no_renewal_no_hidden_hits_no_private_summary(self):
        state = timeline.load(self.db, 1)
        original = deepcopy(state)
        options = ('--name', '雨伞')
        result = self.search(*options)
        self.assertEqual(result, self.search(*options, snapshot=state))
        self.assertEqual(result['matches'][0]['summary'], {'temperature': 0, 'color': '蓝'})
        self.assertEqual(refs(result), ['item:a', 'item:b', 'detail:living_room:stand'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertNotIn('concealed', json.dumps(result))
        self.assertEqual(state, original)
        for key in ['concealed', 'under', 'indirect', 'polar_bear_doll', 'missing']:
            row = self.search('--ref', 'item:' + key, '--recent', '1')
            self.assertEqual(row['matches'], [])
            self.assertNotIn('recent', row)
            self.assertTrue(row['complete'])

    def test_direct_grant_not_transitive_or_an_inventory_grant(self):
        options = ('--scope', 'observed', '--name', '雨伞')
        self.assertEqual(refs(self.search(*options)), ['item:a'])
        self.assertFalse(self.search(*options, '--scene', 'kitchen')['complete'])
        state = timeline.load(self.db, 1)
        state['characters']['tursom']['observation_sources'] = ['anna']
        state['characters']['anna']['spatial'] = {'scene': 'kitchen'}
        state['characters']['anna']['observation_sources'] = ['sensor']
        state['characters']['sensor'] = {'capabilities': ['perception.Local'], 'spatial': {'scene': 'living_room'}}
        self.assertEqual(refs(self.search(*options, snapshot=state)), ['item:a', 'item:b'])
        self.assertEqual(refs(self.search('--scope', 'observed', '--type', 'core.Item', snapshot=state)),
                         ['item:a', 'item:b', 'item:mat'])

    def test_cross_domain_denied_before_native_reads(self):
        view = timeline.reader(self.db, 1)
        for space, actor in [('graph', 'tursom'), ('abstract', 'tursom'), ('native', 'anna')]:
            view.hot['evolution'] = {'active': 'dream', 'facets': {'dream': {'layer': 'sleep', 'actor': 'character:' + actor}},
                                     'layers': {'sleep': {'space': space}}}
            with patch.object(view, 'get', side_effect=AssertionError), patch.object(view, 'items', side_effect=AssertionError):
                denied = self.search('--ref', 'item:a', '--recent', '2', snapshot=view)
                self.assertFalse(denied['complete'])
                self.assertEqual(denied['matches'], [])
                self.assertNotIn('recent', denied)

    def test_components_are_searchable_only_through_projected_fields(self):
        self.play(definitions={
            'properties': {'local.water': {'type': 'std.Count', 'label': '水量', 'audience': 'observable'},
                           'local.private': {'type': 'core.Text', 'label': '备注', 'audience': 'hidden'}},
            'components': {'local.Tank': {'properties': {'water': 'local.water', 'memo': 'local.private'}}},
        }, components={ref: {'local.Tank': {'water': 0, 'memo': 'PRIVATE'}} for ref in ('item:a', 'item:b')})
        result = self.search('--type', 'local.Tank')
        self.assertEqual(refs(result), ['item:a'])
        self.assertEqual(result['matches'][0]['summary']['local.Tank.water'], 0)
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertEqual(self.search('--ref', 'item:b')['matches'][0]['summary'], {})
        self.assertEqual(self.search('--type', 'local.Tank', snapshot=timeline.load(self.db, 2)), result)

    def test_version_branch_undo_and_demoted_detail(self):
        options = ('--name', '雨伞', '--limit', '1')
        first = self.search(*options)
        timeline.mark(self.db, 'other', 1, branch=True, activate=False)
        with self.assertRaisesRegex(ValueError, '游标'):
            self.search(*options, '--cursor', first['next_cursor'], branch='other')
        self.play(minutes=6)
        with self.assertRaises(story.VersionConflict):
            self.search(*options, version=first['version'])
        self.assertEqual(refs(self.search('--ref', 'item:mat')), [])
        self.assertEqual(refs(self.search('--name', '杯垫')), ['detail:kitchen:mat'])
        self.assertEqual(refs(self.search('--ref', 'detail:kitchen:mat')), ['detail:kitchen:mat'])
        self.assertEqual(refs(self.search('--name', '杯垫', branch='other')), ['item:mat'])
        self.assertNotIn('color', self.search('--ref', 'item:a')['matches'][0]['summary'])
        timeline.move(self.db, 1)
        with self.assertRaisesRegex(ValueError, '游标'):
            self.search(*options, '--cursor', first['next_cursor'])

    def test_effective_room_and_recent_receipts_are_branch_local(self):
        timeline.mark(self.db, 'other', 1, branch=True, activate=False)
        self.play(action('take', 'inventory.PickUp', 'a'), action('go', 'spatial.Move', route=['living_room']))
        row, = self.search('--ref', 'item:a')['matches']
        self.assertEqual(row['location'], {'scene': 'living_room', 'relation': 'held'})
        self.assertNotIn('item:a', refs(self.search('--type', 'core.Item', '--scene', 'bedroom')))
        self.assertEqual(refs(self.search('--type', 'core.Item', '--scene', 'living_room')), ['item:a'])
        self.play(action('put', 'inventory.Drop', 'a'))
        options = ('--ref', 'item:a', '--recent', '3')
        recent = self.search(*options)['recent']
        self.assertEqual([a['id'] for a in recent['actions']], ['put', 'take'])
        self.assertEqual(recent['actions'][0]['roles'], {'item': 'item:a'})
        self.assertNotIn('PRIVATE', json.dumps(recent))
        self.assertNotIn('effects', json.dumps(recent))
        self.assertEqual(self.search(*options, branch='other')['recent']['actions'], [])
        self.assertEqual(self.search(*options, '--generation', '2')['matches'], [])
        self.assertEqual(self.search(*options, '--action-type', 'inventory.PickUp')['recent']['actions'],
                         recent['actions'][1:])
        with patch.object(locate, 'HISTORY_WINDOW', 1):
            window = self.search(*options)['recent']
            self.assertFalse(window['complete'])
            self.assertEqual(window['actions'], recent['actions'][:1])

    def test_indexed_and_direct_reads(self):
        view = timeline.reader(self.db, 1)
        with patch.object(blocks.View, 'full', side_effect=AssertionError), \
                patch.object(view, 'items', wraps=view.items) as scan:
            self.search('--ref', 'item:b', snapshot=view)
            self.search('--ref', 'detail:living_room:stand', snapshot=view)
            scan.assert_not_called()
            self.search('--scene', 'bedroom', '--type', 'core.Item', snapshot=view)
            scan.assert_called_once_with('@item/bedroom/')
            scan.reset_mock()
            self.search('--scope', 'observed', '--name', '雨伞', snapshot=view)
            scan.assert_called_once_with('@item/bedroom/')

    def test_action_status_generation_and_related_role_redaction(self):
        state = timeline.load(self.db, 1)
        # Isolate projection from the particular action packages installed in this story.
        state['generations']['item:a'] = 2
        receipt = dict(type='local.Make', at=1, roles={'device': 'item:a', 'product': 'item:b', 'other': 'item:under'},
                       generations={'device': 2, 'product': 1, 'other': 1}, params={'text': 'PRIVATE'},
                       captured={'status': 'success', 'text': 'PRIVATE'}, effects=[{'value': 'PRIVATE'}])
        state['turn']['outcomes'] = [
            dict(receipt, id='made'),
            dict(receipt, id='old', generations={**receipt['generations'], 'device': 1}),
            dict(receipt, id='failed', captured={'status': 'blocked', 'reason': 'PRIVATE'}),
        ]
        options = ('--ref', 'item:a', '--action-type', 'local.Make', '--recent', '1')
        result = self.search(*options, '--status', 'success', snapshot=state)
        row, = result['recent']['actions']
        self.assertEqual((row['id'], row['status']), ('made', 'success'))
        self.assertEqual(row['roles'], {'device': 'item:a', 'product': 'item:b'})
        self.assertEqual(row['generations'], {'device': 2, 'product': 1})
        self.assertNotIn('PRIVATE', json.dumps(result))
        latest, = self.search(*options, snapshot=state)['recent']['actions']
        self.assertEqual((latest['id'], latest['status']), ('failed', 'blocked'))

    def test_parser_and_bad_arguments(self):
        args = self.parser.parse_args(['--slot', 'test', 'locate', '--name', '雨伞', '--version', 'v'])
        self.assertEqual((args.name, args.term), ('test', '雨伞'))
        for options in [(), ('--name', ' '), ('--ref', 'node:a'), ('--type', 'core.Item', '--generation', '1'),
                        ('--name', '雨伞', '--limit', '101'), ('--ref', 'item:a', '--recent', '11'),
                        ('--name', '雨伞', '--recent', '1'), ('--ref', 'item:a', '--cursor', 'invalid')]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.search(*options)
        args = self.parser.parse_args(['--node', '1', 'locate', '--name', '雨伞', '--version', 'v'])
        with self.assertRaisesRegex(ValueError, '分支头'):
            locate.query(None, args, self.db, 1, 'v')
