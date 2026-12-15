from copy import deepcopy
import sqlite3
import unittest
from unittest.mock import patch

from projection import panel
import resource_catalog
import setting
from state import initial, advance
from story_sdk import RuleSet, Component, Event
from test_package_fixtures import manifest, resource
import timeline as tree
from type_modules import reflect
from type_system.sdk import Module


def turn(**fields):
    return {'input': '观察', 'narration': '观察', 'minutes': 0, **fields}


def local(maximum=20):
    return {'types': {'local.Energy': {'base': 'core.Integer', 'min': 0, 'max': maximum}},
            'properties': {'local.power': {'type': 'local.Energy', 'label': '电量', 'audience': 'self'}},
            'components': {'local.Battery': {'properties': {'charge': 'local.power'}}}}


def battery(charge):
    return {'character:tursom': {'local.Battery': {'charge': charge}}}


def with_battery(base, charge):
    components = deepcopy(base['components'])
    components['character:tursom']['local.Battery'] = {'charge': charge}
    return components


class TestModules(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        tree.schema(self.db)

    def test_registered_extension_is_a_timed_property(self):
        def edit(change, **kwargs):
            return turn(changes={'characters': {'tursom': {'extensions': {'cell': change}}}}, **kwargs)

        tree.start(self.db, initial())
        draft = edit({'property': 'local.power', 'value': 7, 'remaining_minutes': 5}, definitions=local())
        first = tree.play(self.db, draft)
        after = tree.play(self.db, edit({'increase': 2}, minutes=2))
        state = tree.load(self.db, after)
        entry = state['characters']['tursom']['extensions']['cell']
        self.assertNotIn('label', entry)
        self.assertEqual(entry['value'], 9)
        self.assertEqual(entry['remaining_minutes'], 3)
        self.assertIn('9/20（剩余 3 分钟）', [r['value'] for r in panel(state, brief=True)])
        self.assertNotIn('电量', [r['label'] for r in panel(state, observer='anna')])
        for change in ({'value': 21}, {'increase': 12}, {'importance': 'critical'}):
            with self.assertRaises(ValueError):
                advance(state, edit(change))
        last = tree.play(self.db, turn(minutes=3))
        self.assertNotIn('cell', tree.load(self.db, last)['characters']['tursom']['extensions'])
        self.assertEqual(tree.load(self.db, first)['characters']['tursom']['extensions']['cell']['value'], 7)

    def test_registered_extension_rejects_unsafe_binding(self):
        def draft(field):
            return turn(definitions=local(), changes={'world': {'extensions': {'cell': field}}})
        for entry in ({'property': 'local.power', 'value': 1},
                      {'property': 'local.missing', 'value': 3},
                      {'property': 'local.power', 'audience': 'public', 'value': 4},
                      {'type': 'Integer', 'label': '电量', 'value': 4}):
            with self.assertRaises(ValueError):
                advance(initial(), draft(entry))

    def test_story_graph_and_resource(self):
        config = setting.story('herbalist').model_copy(deep=True)
        config.content.append('magic')
        start = config.starts[config.default_start]
        config.archetypes['story.Spirit'] = setting.Archetype(capabilities=[
            'spatial.Located', 'perception.Local', 'anatomy.Pose', 'economy.Wallet', 'social.Relations',
            'inventory.Carrier', 'cognition.Skills'])
        config.cast_archetypes['traveler'] = 'story.Spirit'
        start.components = {'character:traveler': {'magic.Caster': {'mana': {'current': 30, 'capacity': 120}}}}
        with patch.object(setting, 'story', return_value=config):
            state = initial(story_id='herbalist')
        self.assertNotIn('body', state['characters']['traveler'])
        self.assertNotIn('mind', state['characters']['traveler'])
        draft = turn(graph={
            'nodes': {'gem': {'type': 'magic.Crystal', 'properties': {'energy': 400}}},
            'edges': {'feed': {'type': 'magic.Channel', 'source': 'character:traveler', 'target': 'node:gem',
                               'properties': {'rate': 3}}}},
            components={'character:traveler': {'magic.Caster': {'mana': {'decrease': 5}}}})
        tree.start(self.db, state)
        with patch.object(resource_catalog, 'load', side_effect=AssertionError('must not reload packages')):
            node = tree.play(self.db, draft)
            result = tree.load(self.db, node)
        view = {row['key']: row['value'] for row in panel(result, brief=True)}
        self.assertEqual(view['magic.Caster.mana'], '25/120')
        self.assertEqual(view['energy'], '400/500')
        self.assertEqual(view['rate'], '3点/分')
        self.assertNotIn('magic.Caster.mana', {r['key'] for r in panel(result, observer='keeper')})
        meta = reflect(result)['entries']
        self.assertEqual(meta['magic.reserve']['usages'], ['magic.Caster'])
        self.assertIn('magic.Channel', meta['magic.Crystal']['usages'])
        self.assertEqual(meta['magic.Mana']['dependencies'], ['std.Resource'])
        rules = RuleSet('example', '1.0.0')

        @rules.on(Event.TimeElapsed)
        def recover(ctx):
            mana = ctx.select(Component('magic.Caster')).prop('mana')
            with ctx.when(mana < 100):
                mana.increase(ctx.minutes)

        result['rulesets'] = [rules.compile()]
        recovered = advance(result, turn(minutes=200))
        self.assertEqual(recovered['components']['character:traveler']['magic.Caster']['mana'],
                         {'current': 120, 'capacity': 120})
        with self.assertRaisesRegex(ValueError, '已由规则包结算'):
            advance(result, turn(minutes=10, components=draft['components']))
        with self.assertRaises(ValueError):
            advance(result, turn(graph={'property_edits': {'node:gem': {'energy': 501}}}))

    def test_pinned_registry_and_branches(self):
        tree.start(self.db, initial())
        old = tree.reader(self.db, 0).hot['$types']
        one = tree.play(self.db, turn(definitions=local(), components=battery(5)))
        digest = tree.reader(self.db, one).hot['$types']
        self.assertNotEqual(digest, old)
        second = tree.play(self.db, turn(components=battery({'increase': 2})))
        self.assertEqual(tree.reader(self.db, second).hot['$types'], digest)
        self.assertEqual(tree.load(self.db, second)['components'], with_battery(tree.load(self.db, 0), 7))
        tree.mark(self.db, 'other', 0, branch=True)
        self.assertNotIn('local.Energy', reflect(tree.load(self.db, 0))['entries'])
        fork = tree.play(self.db, turn(definitions=local(120), components=battery(70)))
        self.assertNotEqual(tree.reader(self.db, fork).hot['$types'], digest)
        self.assertEqual(tree.load(self.db, one)['components'], with_battery(tree.load(self.db, 0), 5))
        self.assertEqual(tree.load(self.db, fork)['components'], with_battery(tree.load(self.db, 0), 70))
        copy = sqlite3.connect(':memory:')
        self.addCleanup(copy.close)
        tree.schema(copy)
        tree.export(self.db, copy, fork)
        self.assertEqual(tree.load(copy, fork), tree.load(self.db, fork))

    def test_type_package_dependencies(self):
        base = Module('battery', '1.0.0')
        energy = base.define('Energy', 'core.Integer', min=0, max=1000)
        ext = Module('phone', '1.0.0', requires={'battery': '1.0.0'})
        ext.define('Energy', energy, max=500)

        def load(*modules):
            manifests = {}
            for module in modules:
                data = module.compile()
                key = data['id']
                types = resource(key + '.Types', 'core.TypePackage', data)
                manifests[key] = manifest(key, types, version=data['version'], requires=data['requires'])
            catalog = resource_catalog.load(['saint_petersburg', *manifests], overrides=manifests)
            return setting.type_definitions(setting.story('old-town'), catalog=catalog)

        self.assertEqual(load(ext, base)['types']['phone.Energy']['max'], 500)
        with self.assertRaises(ValueError):
            load(ext)
        ext.requires = {}
        with self.assertRaises(ValueError):
            load(ext, base)

    def test_conflicts_and_atomicity(self):
        start = initial()
        original = deepcopy(start)
        for block in ({'types': {'core.Integer': {'base': 'core.Text'}}},
                      {'types': {'local.X': {'base': 'local.X'}}},
                      {'types': {'local.X': {'base': 'std.Percentage', 'max': 200}}},
                      {'types': {'local.X': {'base': 'std.Money', 'operations': ['set']}}},
                      {'properties': {'local.x': {'label': 'x', 'type': 'local.Unknown'}}},
                      {'components': {'local.X': {'properties': {'x': 'local.x'}}}}):
            with self.subTest(block=block), self.assertRaises(ValueError):
                advance(start, turn(definitions=block))
        self.assertEqual(start, original)
        rules = RuleSet('example', '1.0.0')

        @rules.on(Event.TimeElapsed)
        def charge(ctx):
            ctx.select(Component('local.Battery')).prop('charge').increase(ctx.minutes)

        start['rulesets'] = [rules.compile()]
        data = advance(start, turn(definitions=local(), components=battery(5)))
        self.assertEqual(advance(data, turn(minutes=50))['components'], with_battery(start, 20))
        for draft in (turn(definitions=local()), turn(minutes=2, components=battery(7)),
                      turn(components=battery(-1)), turn(components=battery(True)),
                      turn(components={'character:absent': {'local.Battery': {'charge': 1}}})):
            with self.assertRaises(ValueError):
                advance(data, draft)
        self.assertEqual(data['components'], with_battery(start, 5))
        cleared = advance(data, turn(components={'character:tursom': {'local.Battery': None}}))
        self.assertEqual(cleared['components'], start['components'])
