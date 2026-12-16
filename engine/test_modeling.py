"""Modeling declarations, pinning and per-domain reads, without starting a timeline."""
from copy import deepcopy
import json
import unittest

from pydantic import JsonValue, TypeAdapter

import modeling
import setting
from test_package_fixtures import manifest, manifest_for, resource


def story(**options):
    return setting.Story(name='Test', world='demo', initial_control='anna', cast={'anna': 'demo.Anna'},
                         default_start='home', starts={'home': {}}, modeling=options)


def pinned(policy):
    return {'resources': {'modeling': policy}}


class ModelingTest(unittest.TestCase):
    def test_defaults_and_old_snapshots(self):
        world, config = setting.World(name='World'), story()
        start = config.starts['home']
        for obj in (world, config, start):
            self.assertNotIn('modeling', obj.model_dump(mode='json'))
        result = modeling.policy(world, config, start)
        self.assertEqual(result['preset'], 'daily')
        self.assertEqual(result['overrides'], {})
        for state in ({}, {'resources': {}}, pinned(result)):
            before = deepcopy(state)
            for domain in ('clothing', 'footwear', 'inventory', 'relationships', 'needs'):
                self.assertEqual(modeling.level(state, domain), 'standard')
            for domain in ('environment', 'physiology', 'unlisted'):
                self.assertEqual(modeling.level(state, domain), 'minimal')
            self.assertEqual(state, before)

    def test_domains_inherit_but_explicit_preset_resets_even_if_same(self):
        world = setting.World(name='World', modeling={'preset': 'survival',
                                                     'domains': {'clothing': 'minimal', 'music': 'standard'}})
        start = setting.Start()
        result = modeling.policy(world, story(domains={'music': 'detailed'}), start)
        self.assertEqual(result['preset'], 'survival')
        self.assertEqual(result['domains']['music'], 'detailed')
        self.assertEqual(result['domains']['clothing'], 'minimal')
        self.assertEqual(result['domains']['footwear'], 'standard')
        for domain in ('environment', 'equipment_wear', 'supplies', 'body_load'):
            self.assertEqual(result['domains'][domain], 'detailed')
        for preset, clothing, environment, music in (
                ('survival', 'standard', 'detailed', 'minimal'), ('daily', 'standard', 'minimal', 'minimal'),
                ('minimal', 'minimal', 'minimal', 'minimal'), ('custom', 'minimal', 'minimal', 'minimal'),
                ('detailed', 'detailed', 'detailed', 'detailed')):
            with self.subTest(preset=preset):
                config = story(preset=preset, domains={'footwear': 'standard'})
                state = pinned(modeling.policy(world, config, start))
                self.assertEqual(modeling.level(state, 'clothing'), clothing)
                self.assertEqual(modeling.level(state, 'environment'), environment)
                self.assertEqual(modeling.level(state, 'music'), music)
                self.assertEqual(modeling.level(state, 'footwear'), 'standard')

    def test_native_author_loading_and_owner_priority(self):
        start = {
            'characters': {'anna': {'modeling': {'domains': {'footwear': 'minimal', 'needs': 'detailed'}}}},
            'items': {'boot_r': {'modeling': {'domains': {'footwear': 'detailed'}}}, 'boot_l': {}},
            'graph': {'nodes': {'foot_r': {'type': 'body.Part'}}},
            'modeling': {'node:foot_r': {'domains': {'footwear': 'standard'}}},
        }
        demo = manifest('demo',
                        resource('demo.Map', 'narrative.Map', {}),
                        resource('demo.World', 'narrative.World', dict(name='World', slug='demo', layout='demo.Map',
                                 lore={}, stdlib=['body'], modeling={'preset': 'minimal'})),
                        resource('demo.Anna', 'narrative.Character', {'identity': {'name': 'Anna'}}),
                        resource('demo.Story', 'narrative.Story', dict(name='Test', slug='demo', world='demo.World',
                                 initial_control='anna', cast={'anna': 'demo.Anna'}, default_start='home',
                                 starts={'home': start}, modeling={'domains': {'clothing': 'standard'}})),
                        builtins=('narrative',))
        manifests = {'narrative': manifest_for('narrative'), 'demo': demo}
        with setting.use_manifests(manifests):
            config = setting.story('demo')
            origin = config.starts['home']
            result = modeling.policy(setting.world(config.world), config, origin)
            self.assertEqual(origin.model_dump(exclude_unset=True), start)
        self.assertEqual(result['preset'], 'minimal')
        self.assertEqual(result['domains']['clothing'], 'standard')
        self.assertEqual(set(result['overrides']), {'item:boot_r', 'character:anna', 'node:foot_r'})
        state = pinned(json.loads(json.dumps(result)))
        actor, boot, foot = 'character:anna', 'item:boot_r', 'node:foot_r'
        self.assertEqual(modeling.level(state, 'footwear', boot, foot, actor), 'detailed')
        self.assertEqual(modeling.level(state, 'footwear', foot, boot, actor), 'standard')
        self.assertEqual(modeling.level(state, 'footwear', 'item:boot_l', actor), 'minimal')
        self.assertEqual(modeling.level(state, 'needs', boot, foot, actor), 'detailed')
        self.assertEqual(modeling.level(state, 'needs', 'character:other'), 'minimal')
        start['graph']['nodes']['foot_r']['type'] = 'body.PartStatus'
        with self.assertRaisesRegex(ValueError, 'node:foot_r'), setting.use_manifests(manifests):
            self.fail('non-part accepted')

    def test_frozen_json_and_one_off_grade(self):
        config = story(domains={'music': 'standard'})
        start = setting.Start(items={'boot': {'modeling': {'domains': {'footwear': 'minimal'}}}})
        result = modeling.policy(setting.World(name='World'), config, start)
        self.assertEqual(TypeAdapter(JsonValue).validate_python(result, strict=True), result)
        config.modeling['domains']['music'] = 'minimal'
        start.items['boot']['modeling']['domains']['footwear'] = 'detailed'
        self.assertEqual(result['domains']['music'], 'standard')
        for layer in (result, result['domains'], result['overrides'], result['overrides']['item:boot']):
            with self.assertRaises(TypeError):
                layer['new'] = 'minimal'
            with self.assertRaises(TypeError):
                layer.clear()
        state = pinned(deepcopy(result))
        self.assertEqual(modeling.level(state, 'footwear', 'item:boot', grade='detailed'), 'detailed')
        self.assertEqual(modeling.level(state, 'footwear', 'item:boot'), 'minimal')
        with self.assertRaises(ValueError):
            modeling.level(state, 'footwear', grade='daily')

    def test_invalid_author_declarations(self):
        for bad in ({'preset': 'standard'}, {'domains': {'bad key': 'minimal'}}, {'domains': []}, {'typo': {}}):
            with self.subTest(options=bad), self.assertRaises(ValueError):
                setting.World(name='World', modeling=bad)
        for bad in (None, {}, {'preset': 'daily', 'domains': {}}, {'domains': {'footwear': 'daily'}},
                    {'domains': {'clothing': True}}, {'domains': {'': 'minimal'}}):
            for group in ('characters', 'items'):
                with self.subTest(group=group, override=bad), self.assertRaisesRegex(ValueError, 'modeling'):
                    setting.Start.model_validate({group: {'test': {'modeling': bad}}})
            with self.subTest(part=bad), self.assertRaises(ValueError):
                setting.Start(graph={'nodes': {'foot': {'type': 'body.Part'}}}, modeling={'node:foot': bad})
        for ref in ('foot', 'node:missing', 'scene:home', 'node:foot.extra'):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                setting.Start(modeling={ref: {'domains': {'footwear': 'minimal'}}})
