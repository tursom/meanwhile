"""Contract checks using synthetic baselines and disposable HTTP slots only."""

from copy import deepcopy
import json
import os
from unittest import TestCase
from unittest.mock import patch

from .assistant import Assist
from .save_export_graph import Person, Selection
from .service import QUERIES, bridge
from .studio_operations import operations
from .test_http import IsolatedHTTP, MAIN, SAVE
import author_actors
import author_rules
import stdlib


class OperationContracts(TestCase):
    def test_pinned_and_read_only(self):
        state = {'definitions': {'stdlib': {'spatial': stdlib.VERSION, 'perception': stdlib.VERSION}},
                 'rewrites': {'transforms': {'a': {'record': {'type': 'local.Success'}}}}}
        before = deepcopy(state)
        author = operations(state)['author']
        self.assertEqual(state, before)
        self.assertEqual(set(author['capabilities']), {k for k, _ in stdlib.capabilities(stdlib.pinned(state['definitions']))})
        self.assertEqual(author['capabilities']['perception.Local']['requires'], ['spatial.Located'])
        self.assertNotIn('biology.Body', author['capabilities'])
        self.assertIn('local.Success', author['receipts'])
        self.assertNotIn('install_types', author['operations'])
        author['operations'].clear()
        self.assertIn('status', operations(state)['author']['operations'])

    def test_ai_config_is_not_disclosed(self):
        state = {'definitions': {'stdlib': {}}}
        with patch.dict(os.environ, STORY_ASSISTANT_BASE_URL=''):
            self.assertFalse(operations(state)['assistant']['enabled'])
        with patch.dict(os.environ, STORY_ASSISTANT_BASE_URL='https://private.invalid',
                        STORY_ASSISTANT_API_KEY='private-key', STORY_ASSISTANT_MODEL='private-model'):
            spec = operations(state)['assistant']
        self.assertTrue(spec['enabled'])
        self.assertNotIn('private', json.dumps(spec))
        props = Assist.model_json_schema()['properties']
        self.assertEqual(spec['modes'], props['mode']['enum'])
        self.assertEqual(spec['fields'], props['field']['enum'])
        self.assertEqual(spec['maxInstruction'], props['instruction']['maxLength'])


class OperationHTTP(IsolatedHTTP):
    features = frozenset({'export'})

    def test_studio_and_export(self):
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        self.call(MAIN + '/studio', expected=403)
        studio = self.call(MAIN + '/studio', token='admin')
        spec = studio['catalog']['operations']
        author = spec['author']
        self.assertEqual(author['maxOperations'], studio['author_schema']['properties']['operations']['maxItems'])
        self.assertTrue((author_actors.OPS | author_rules.OPS | {'install_types'}) <= author['operations'].keys())
        for name, schema in author['operations'].items():
            self.assertEqual(schema['properties']['op']['const'], name)
        rule = author['operations']['rule']['properties']
        self.assertIn('prevent_decrease', rule['effect']['anyOf'][0]['discriminator']['mapping'])
        self.assertEqual(set(spec['queries']), set(QUERIES))
        self.assertNotIn('--slot', json.dumps(spec['queries']))
        graph = spec['queries']['graph']['subcommands']
        self.assertIn('locate', graph)
        self.assertIn('--director', {p['name'] for p in graph['preview']['parameters']})
        path = SAVE + '/nodes/0/characters/keeper/export/options'
        self.call(path, {}, expected=403)
        options = self.call(path, {}, 'admin')['catalog']
        self.assertEqual(options['format'], 'character-export/1')
        self.assertEqual(options['snapshot'], Person.model_json_schema()['properties']['snapshot']['items']['enum'])
        self.assertEqual(options['maxCharacters'], Selection.model_json_schema()['properties']['characters']['maxProperties'])
        self.assertTrue(set(options['groups']) <= Person.model_fields.keys())
        self.assertEqual(set(options['flags']), {'opening', 'standalone'})
