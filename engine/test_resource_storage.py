"""Resource envelopes are opaque to storage; only invocation syntax is public."""

from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

import blocks
from contracts import default_rules
import resource_catalog
import state
import story
from test_package_fixtures import manifest, resource
import timeline


TURN = {'input': 'observe', 'narration': 'Quiet.', 'minutes': 1}
CALL = {'action': 'demo.observe', 'actor': 'anna'}


class ResourceContracts(unittest.TestCase):
    def test_invoke_is_closed_bounded_and_recordable(self):
        rules = default_rules()
        schema = Draft202012Validator(rules.schema('turn'))
        self.assertEqual(rules.turn.model_validate(TURN).invoke, [])
        for calls in ([], [CALL], [CALL] * 32):
            request = {**TURN, 'invoke': calls}
            schema.validate(request)
            self.assertEqual(rules.turn.model_validate(request).model_dump(mode='json', exclude_unset=True), request)
            record = rules.record.model_validate(dict(request, changes={}, payments=[]))
            self.assertEqual(record.model_dump(mode='json')['invoke'], calls)
        for calls in (None, CALL, [CALL] * 33, [None], ['demo.observe'], [{}], [{'actor': 'anna'}],
                      [{'action': 'demo.observe'}], [dict(CALL, action=1)], [dict(CALL, actor=False)],
                      [dict(CALL, actor=' ')], [dict(CALL, action='')], [dict(CALL, params={})],
                      [CALL, dict(CALL, effects=[])], [dict(CALL, actor={'id': 'anna'})]):
            with self.subTest(calls=calls):
                request = {**TURN, 'invoke': calls}
                self.assertFalse(schema.is_valid(request))
                with self.assertRaises(ValueError):
                    rules.turn.model_validate(request)
                with self.assertRaises(ValueError):
                    rules.record.model_validate(dict(request, changes={}, payments=[]))
        with self.assertRaises(ValueError):
            rules.turn.model_validate(dict(TURN, invoke=(CALL,)))

    def test_snapshot_only_json_object(self):
        rules = default_rules()
        root = state.initial()
        schema = Draft202012Validator(rules.schema('snapshot'))
        schema.validate(root)
        for bad in (None, [], False, 1, 'text', {1: 'bad'}, {'nested': [object()]}, {'key': (1,)}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rules.snapshot.model_validate(dict(root, resources=bad))
        for edits in ({'resources': {}}, {'changes': {'resources': {'catalog': {}}}},
                      {'changes': {'invoke': [CALL]}}):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                rules.turn.model_validate({**TURN, **edits})


class ResourceStorage(unittest.TestCase):
    def database(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        return db

    def test_absent_and_empty_keep_local_path(self):
        root = state.initial()
        root.pop('resources', None)
        self.assertNotIn('invoke', root['turn'])
        for data in (root, dict(root, resources={})):
            with self.subTest(empty='resources' in data):
                db = self.database()
                timeline.start(db, data)
                self.assertEqual(timeline.load(db, 0), data)
                with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
                    window = timeline.window(db, 0, context=True)
                    self.assertEqual('resources' in window, 'resources' in data)
                    node = timeline.play(db, TURN)
                self.assertEqual(timeline.load(db, node), state.advance(data, TURN))

    def test_opaque_payload_without_catalog_and_nonfinite_rejection(self):
        root = state.initial()
        data = dict(root, resources={'': {'a.b': [None, True, 1, 1.0]}, '$blocks': 'opaque'})
        db = self.database()
        timeline.start(db, data)
        self.assertEqual(json.dumps(timeline.load(db, 0)['resources']), json.dumps(data['resources']))
        self.assertIsNone(timeline.reader(db, 0).get(blocks.RESOURCE_CATALOG))
        for key in ('catalog', 'events'):
            for value in (float('nan'), float('inf'), float('-inf')):
                invalid = self.database()
                with self.subTest(key=key, value=value), self.assertRaises(ValueError), invalid:
                    timeline.start(invalid, dict(root, resources={key: [value]}))
                self.assertEqual(invalid.execute('SELECT count(*) FROM nodes').fetchone(), (0,))

    def test_resource_bindings_keep_actor_slice_without_remote_history(self):
        root = state.initial()
        root['graph']['events']['remote'] = {'summary': 'Off screen', 'participants': ['anna']}
        system = resource('demo.System', 'core.System', {})
        action = resource(CALL['action'], 'core.Action', {
            'system': 'demo.System', 'effects': [{'emit': 'demo.Seen'}]})
        catalog = resource_catalog.load_closed({'demo': manifest('demo', system, action)})
        catalog['lore'] = []
        root['resources'] = {'catalog': catalog, 'seed': 1, 'serial': 0, 'actors': {}, 'events': [], 'clock': 0,
                             'bindings': {who: ['demo.System'] for who in root['characters']}}
        root = state.normalize(root)
        db = self.database()
        timeline.start(db, root)
        view = timeline.reader(db, 0)
        window = view.window(context=True)
        self.assertNotIn('remote', window['graph']['events'])
        self.assertEqual(window['resources'], root['resources'])
        facts, _ = story.context_facts(window, view)
        self.assertEqual(facts['state']['resources']['actions']['anna'], [CALL['action']])
        self.assertEqual(view.preview(TURN)['characters'], state.advance(root, TURN, count_turn=False)['characters'])
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
            node = timeline.play(db, TURN)
        self.assertEqual(timeline.load(db, node), state.advance(root, TURN))
        invoked = timeline.play(db, dict(TURN, invoke=[CALL]))
        restored = timeline.load(db, invoked)
        self.assertEqual(restored['turn']['invoke'], [CALL])
        self.assertEqual(restored['resources']['events'][0]['event'], 'demo.Seen')
        self.assertEqual(timeline.load(db, 0), root)

    def test_cold_catalog_and_exact_json_across_history_and_forks(self):
        db = self.database()
        marker = 'frozen-definition' * 128
        root = state.initial()
        first = state.advance(root, TURN)
        root['resources'] = {'seed': 7, 'catalog': {'data': [marker, True, None]}, 'serial': 0,
                             'actors': {'anna': {'demo.Power': {'active': True}}},
                             'bindings': {'anna': ['demo.system']}, 'events': [None, 1.5], 'clock': 0}
        timeline.start(db, root)
        first['resources'] = deepcopy(root['resources'])
        first['turn']['invoke'] = [CALL]
        first['resources']['actors']['anna']['demo.Power']['active'] = 1
        first['resources']['events'] = [{'.$/\x00': [True, False, -0.0, None]}]
        timeline.append(db, first, root)
        self.assertEqual(timeline.reader(db, 0).root, timeline.reader(db, 1).root)
        second = deepcopy(first)
        second['step'] = 2
        second['resources']['catalog']['data'][1] = 1
        second['resources']['events'] = [{'.$/\x00': [1, 0, 0.0, None]}]
        with patch.object(timeline, 'INTERVAL', 2):
            timeline.append(db, second, first)
        self.assertNotEqual(timeline.reader(db, 1).root, timeline.reader(db, 2).root)
        timeline.mark(db, 'side', 1, branch=True)
        side = dict(first, step=2, resources={'catalog': None, '$timeline': []})
        timeline.append(db, side, first)
        empty = dict(side, step=3, resources={})
        timeline.append(db, empty, side)
        self.assertIsNone(timeline.reader(db, 4).get(blocks.RESOURCE_CATALOG))
        for raw, in db.execute('SELECT snapshot FROM nodes'):
            self.assertNotIn(marker, raw)
        snapshots = [root, first, second, side, empty]
        for node, _, _, restored in timeline.iter_nodes(db):
            self.assertEqual(json.dumps(restored['resources']), json.dumps(snapshots[node]['resources']))
            self.assertEqual(restored['turn'], snapshots[node]['turn'])
        copy = self.database()
        timeline.export(db, copy, 2)
        self.assertEqual(list(timeline.history(copy, 2, -1)), [(2, second), (1, first), (0, root)])

    def test_invalid_hot_or_missing_cold_catalog_is_not_silently_ignored(self):
        db = self.database()
        root = state.initial()
        del root['resources']
        timeline.start(db, root)
        hot = timeline.reader(db, 0).hot
        for invalid in (None, [], {'catalog': {'injected': True}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                timeline._frame(dict(hot, resources=invalid), 0)
        missing = dict(hot, resources={'catalog': None})
        db.execute('UPDATE nodes SET snapshot=? WHERE id=0', (json.dumps(missing),))
        with self.assertRaises(ValueError):
            timeline.window(db, 0, context=True)
        with self.assertRaises(ValueError):
            timeline.play(db, TURN)
        self.assertEqual(timeline.active(db)[1], 0)
