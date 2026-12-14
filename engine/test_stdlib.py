"""Per-story contracts, branch-local catalogues and standard module boundaries."""

from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

import contracts
import setting
import state
import stdlib
import timeline
from stdlib import std
from stdlib.declarations import StandardModule
from type_modules import builtin_definitions, reflect
from type_system.capabilities import Capability, seed
from type_system.registry import TypeRegistry, ValueType
from type_system.values import PRIMITIVES, capabilities, resolve_value, validate_value


def turn(**changes):
    return {'input': '记录', 'narration': '已记录。', 'minutes': 1, **changes}


class DeclarationTest(unittest.TestCase):
    def test_percentage_follows_catalogue_in_registry_and_subtypes(self):
        self.assertNotIn('std.Percentage', PRIMITIVES)
        raw = stdlib.catalogue(())
        raw['types']['std.Percentage']['max'] = 80
        rules = contracts.Contracts(raw, modules=())
        with patch.object(contracts, 'for_modules', return_value=rules):
            data = builtin_definitions(stdlib=[])
        self.assertEqual(rules.types['std.Percentage'].max, 80)
        self.assertEqual(resolve_value(data, 'std.Percentage')['max'], 80)
        derived = ValueType(base='std.Percentage').compile(data['types'])
        validate_value(derived, 80)
        with self.assertRaises(ValueError):
            validate_value(derived, 81)
        self.assertEqual(std.TYPES['std.Percentage']['max'], 100)

    def test_implicit_aliases_cannot_shadow_each_other(self):
        props = {'first.level': std.prop('core.Integer', '等级', 'self'),
                 'second.level': std.prop('core.Text', '楼层', 'self')}
        for helper in (std.bindings, std.optional_fields):
            with self.subTest(helper=helper), self.assertRaisesRegex(ValueError, 'first.level.*second.level'):
                helper(props)
            with self.assertRaises(ValueError):
                helper({'unqualified': props['first.level']})

    def test_assembly_checks_cross_module_conflicts(self):
        primary = StandardModule(actor_properties={'a.name': std.prop('core.Text', '名称', 'self')})
        secondary = StandardModule(actor_properties={'b.name': std.prop('core.Text', '名称', 'self')})
        with patch.object(stdlib, 'module', side_effect=[primary, secondary]), self.assertRaisesRegex(ValueError, 'name'):
            stdlib.catalogue(('a', 'b'))
        bad = StandardModule(overrides={'core.Snapshot': {'step': 'core.Text'}})
        with patch.object(stdlib, 'module', return_value=bad), self.assertRaisesRegex(ValueError, 'step'):
            stdlib.catalogue(('bad',))

    def test_declarative_capability_and_profile_seed(self):
        cap = Capability({'stats': ('demo.Stats', {'tags': []})}, initializers={'stats.tags': 'settings.tags'})
        spec = StandardModule(capabilities={'demo.Unit': cap},
                              types={'demo.Stats': std.struct({'tags': 'List<core.Text>'})})
        profile = {'settings': {'tags': ['x']}}
        with patch.object(stdlib, 'MODULES', ('demo',)), patch.object(stdlib, 'module', return_value=spec):
            rules = contracts.Contracts(stdlib.catalogue(('demo',)), modules=('demo',))
            self.assertEqual(rules.types['core.Character'].fields['stats'], 'demo.Stats')
            first = seed(profile, ['demo.Unit'])
            first['stats']['tags'].append('y')
            self.assertEqual(seed(profile, ['demo.Unit']), {'stats': {'tags': ['x']}})
        with self.assertRaises(ValueError):
            Capability({}, initializers={'other.field': 'settings.tags'}).seed(profile)
        for appearance in ({}, {'appearance': None}):
            body = seed(appearance, ['biology.Body'])['body']
            self.assertIsNone(body['height'])
            self.assertIsNone(body['weight'])

    def test_bounds_preserve_operation_permissions(self):
        types = builtin_definitions()['types']
        self.assertEqual(capabilities(types['spatial.Reach']) & {'set', 'increase', 'decrease'}, {'set'})
        self.assertIn('additive', capabilities(types['psychology.Mood']))
        self.assertIn('additive', capabilities(types['biology.Stamina']))
        self.assertNotIn('set', capabilities(types['std.Money']))
        self.assertTrue(all(pack['version'] == stdlib.VERSION for pack in stdlib.packages(stdlib.MODULES)))


class StandardLibraryTest(unittest.TestCase):
    def story(self, modules=None):
        config = setting.Story.model_validate({
            'name': '试验', 'world': 'empty', 'cast': {'hub': 'civic'}, 'initial_control': 'hub',
            'default_start': 'start', 'starts': {'start': {}}, 'stdlib': modules,
        })
        self.enterContext(patch.object(setting, 'story', return_value=config))
        self.enterContext(patch.object(setting, 'world', return_value=setting.World(name='空域', stdlib=['social'])))
        return config

    def test_empty_overrides_world_and_closes_turn(self):
        config = self.story([])
        data = state.initial(story_id='empty')
        self.assertEqual(data['definitions']['stdlib'], {})
        self.assertEqual(data['components'], {})
        definitions = reflect(data)['entries']
        self.assertFalse({key for key in definitions if key.partition('.')[0] in stdlib.MODULES})
        rules = contracts.for_registry(data['definitions'])
        self.assertNotIn('spatial.Task', rules.types)
        self.assertNotIn('body', rules.types['core.Character'].fields)
        self.assertNotIn('social.Relationship', json.dumps(rules.schema('turn')))
        for mutation in (dict(changes={'characters': {'hub': {'body': {}}}}), dict(changes={'relationships': {}}),
                         dict(changes={'scenes': {}}), dict(routes={'hub': ['here']}), dict(schedule=[{}]),
                         dict(definitions={'properties': {'local.x': {'type': 'social.Affection', 'label': '好感'}}})):
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                state.advance(data, turn(**mutation))
        config.stdlib = None
        self.assertIn('social.Relationship', setting.type_definitions(config)['structs'])
        self.assertEqual(state.advance(data, turn())['definitions'], data['definitions'])

    def test_isolated_catalogues_and_deadlines(self):
        full = state.initial()
        narrow = state.initial(story_id='tide')
        self.assertIn('sexuality', stdlib.DEFAULT)
        self.assertIn('sexuality.Arousal', full['definitions']['components'])
        for name in ('intimacy', 'devices', 'fluids', 'exposure', 'play', 'reproduction'):
            self.assertIn(name, stdlib.MODULES)
            self.assertIn(name, stdlib.DEFAULT)
            self.assertTrue(any(key.startswith(name + '.') for key in full['definitions']['components']))
        self.assertIn('body', stdlib.MODULES)
        self.assertNotIn('body', stdlib.DEFAULT)
        entries = reflect(narrow)['entries']
        self.assertIn('perception.Network', entries)
        for key in ('biology.Body', 'psychology.Mind', 'social.Relations', 'social.willingness', 'core.cash'):
            self.assertNotIn(key, entries)
        draft = turn(changes={'characters': {'anna': {'intimacy': {'willingness': 'willing'}}}})
        full = state.advance(full, draft)
        self.assertFalse(state.advance(narrow, turn())['tracking']['expiry'])
        self.assertIsNone(state.advance(full, turn())['characters']['anna']['intimacy']['willingness'])

    def test_standard_module_rewrites_merge_and_reject_conflicts(self):
        config = self.story(list(stdlib.DEFAULT))
        library = setting.rewrite_library(config)
        self.assertIn('sexuality.Arouse', library['transforms'])
        self.assertIn('intimacy.SetConsentState', library['transforms'])
        config.rewrites = setting.Rewrites.model_validate(
            {'transforms': {'sexuality.Arouse': {}}})
        with self.assertRaisesRegex(ValueError, '重名'):
            setting.rewrite_library(config)

    def test_pinned_modules_and_components(self):
        config = self.story(['production', 'progression'])
        data = state.initial(story_id='empty')
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, data)
        config.stdlib = []
        self.assertNotIn('production.JobBoard', setting.type_definitions(config)['components'])
        draft = turn(components={'world': {'production.JobBoard': {'phase': 'running', 'completion': 30}}})
        with patch.object(setting, 'type_definitions', side_effect=AssertionError('reloaded modules')):
            node = timeline.play(db, draft)
            self.assertEqual(timeline.load(db, node), state.advance(data, draft))
            self.assertEqual(timeline.load(db, 0), data)
        for group, key in [('components', 'production.JobBoard'), ('types', 'production.Completion'),
                           ('stdlib', 'production'), ('properties', 'production.phase')]:
            forged = deepcopy(data)
            del forged['definitions'][group][key]
            with self.subTest(group=group), self.assertRaises(ValueError):
                state.normalize(forged)

    def test_dependencies_and_namespace_integrity(self):
        for bad in (['social', 'social'], ['unknown'], ['anatomy'], ['perception']):
            with self.subTest(names=bad), self.assertRaises(ValueError):
                builtin_definitions(stdlib=bad)
        config = self.story([])
        config.archetypes['story.Human'] = setting.Archetype(capabilities=['biology.Body'])
        with self.assertRaisesRegex(ValueError, 'biology'):
            setting.type_definitions(config)
        registry = TypeRegistry(builtin_definitions(stdlib=[]))
        with self.assertRaises(ValueError):
            registry.declare({'types': {'social.Fake': {'base': 'core.Text'}}}, 'social')

    def test_struct_reuse_in_saved_component(self):
        self.story([])
        data = state.initial(story_id='empty')
        definitions = {'properties': {'local.axis': {'type': 'core.Integer', 'label': '坐标'}},
                       'structs': {'local.Point': {'properties': {'x': 'local.axis', 'y': 'local.axis'}}},
                       'components': {'local.Marker': {'properties': {'at': 'local.Point'}}}}
        attached = {'world': {'local.Marker': {'at_x': 2, 'at_y': 4}}}
        data = state.advance(data, turn(definitions=definitions, components=attached))
        self.assertEqual(state.normalize(data)['components'], attached)
        self.assertIn('local.axis', reflect(data)['entries']['local.Point']['dependencies'])
        data['definitions']['structs']['local.Point']['fields']['x'] = 'core.Text'
        with self.assertRaises(ValueError):
            state.normalize(data)
