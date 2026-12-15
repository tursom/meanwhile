"""Opening-only checks. No database or active save is needed."""

from copy import deepcopy
import unittest

import building_catalog
import resource_catalog
import scenes
import state
from test_package_fixtures import manifest_for


class BuildingCatalog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.start = state.initial(story_id='kitchen', seed=0)

    def unbound(self):
        opening = deepcopy(self.start)
        opening['resources'].pop('building')
        return opening, opening['resources']['catalog']['resources']

    def test_kitchen_fixture(self):
        root = self.start
        self.assertEqual(root['controlled_id'], 'player')
        self.assertEqual(scenes.where(root, 'player'), 'kitchen')
        self.assertTrue({'inventory.Carrier', 'spatial.Located', 'perception.Local'} <=
                        set(root['characters']['player']['capabilities']))
        self.assertFalse(root['evolution'])
        self.assertEqual(set(scenes.graph(root)['kitchen']), {'living_room', 'outside'})
        self.assertEqual([p['door'] for p in root['passages'].values()], ['open', 'open'])
        self.assertIn('tap', root['scenes']['kitchen']['facilities'])
        runtime = root['resources']
        self.assertNotIn('life', runtime['catalog']['packages'])
        self.assertNotIn('life.Hourly', runtime['catalog']['resources'])
        self.assertNotIn('life.Daily', runtime['bindings']['player'])
        self.assertEqual(set(root['items']), {'mat', 'grounds'})
        self.assertEqual(scenes.owners(root), {'grounds': 'player'})
        mat = root['items']['mat']
        self.assertEqual(mat['location']['anchor'], 'counter')
        life = mat['lifecycle']
        self.assertEqual((life['policy'], life['minutes'], life['action']), ('idle', 1440, 'demote'))
        self.assertEqual((life['detail']['scene'], life['detail']['key']), ('kitchen', 'mat'))
        self.assertEqual(set(root['scenes']['kitchen']['details']), {'brewer'})
        b = runtime['building']
        self.assertIs(b['enabled'], True)
        self.assertEqual(b['policies'], dict.fromkeys(root['scenes'], 'forbidden'))
        self.assertEqual(b['sources'], {'kitchen.brewer': dict(name='咖啡机', template='brewer',
                                                            water_ml=400, capacity_ml=600, ambiguous=True)})
        self.assertEqual(b['templates']['brewer'], dict(kind='device', name='咖啡机'))
        self.assertEqual(b['recipes']['brew'], dict(water_ml=200, ingredient='咖啡粉', portions=1, product='咖啡'))
        self.assertEqual(root['components']['item:grounds']['reality.Material'], dict(kind='咖啡粉', portions=2))
        self.assertEqual((b['used'], b['groups']), ([], {}))

    def test_catalog_enforces_typed_direct_links(self):
        catalog = self.start['resources']['catalog']
        self.assertEqual(set(catalog['references']['kitchen.Binding']), {
            'building.Binding', 'kitchen.Policy', 'kitchen.Story', 'reality.Basic', 'reality.Interaction'})
        draft = manifest_for('kitchen')
        binding = next(r for r in draft['resources'] if r['id'] == 'kitchen.Binding')
        binding['data']['contract'] = 'reality.Basic'
        with self.assertRaisesRegex(ValueError, 'building.Contract'):
            resource_catalog.load(['kitchen'], overrides={'kitchen': draft})

    def test_unrelated_and_already_initialized_are_untouched(self):
        root, entries = self.unbound()
        root['story_id'] = 'other'
        for snapshot in ({}, {'resources': {}}, root):
            before = deepcopy(snapshot)
            building_catalog.initialize(snapshot)
            self.assertEqual(snapshot, before)
        root['story_id'] = 'kitchen'
        building_catalog.initialize(root)
        b = root['resources']['building']
        b['used'].append('outside.lamp')
        b['sources'].clear()
        entries['reality.Basic']['data']['templates']['lamp']['name'] = '新名字'
        building_catalog.initialize(root)
        self.assertEqual(root['resources']['building']['used'], ['outside.lamp'])
        self.assertEqual(b['sources'], {})
        self.assertEqual(b['templates']['lamp']['name'], '台灯')

    def test_binding_selects_local_contract_and_strict_scene(self):
        root, entries = self.unbound()
        contract = entries['kitchen.Local'] = deepcopy(entries['reality.Interaction'])
        contract['data']['guidance'] = '核对目标。'
        entries['kitchen.Binding']['data']['contract'] = 'kitchen.Local'
        entries['kitchen.Policy']['data']['scenes']['outside'] = {'strict': True}
        building_catalog.initialize(root)
        b = root['resources']['building']
        self.assertEqual(b['guidance'], '核对目标。')
        self.assertEqual(b['strict_scenes'], ['outside'])
        self.assertEqual(b['policies']['outside'], 'forbidden')

    def test_rejects_invalid_bindings_without_partial_installation(self):
        for path, value in [
            ('reality.Interaction executor', 'external'), ('reality.Interaction validator', 'eval'),
            ('reality.Interaction projection', 'private'), ('reality.Interaction reply', 'write'),
            ('reality.Interaction trigger', 'always'), ('reality.Interaction diagnostic', 'ignore'),
            ('reality.Basic templates lamp op', 'write'), ('reality.Basic recipes brew portions', True),
            ('reality.Basic recipes brew water_ml', 0), ('reality.Basic recipes brew product', ' '),
            ('reality.Basic templates', {f'a{i}': {'kind': 'ordinary', 'name': '物品'} for i in range(129)}),
            ('kitchen.Policy scenes missing', {}), ('kitchen.Policy layout', 'other.Map'),
            ('kitchen.Policy scenes kitchen sources brewer water_ml', 601),
            ('kitchen.Policy scenes kitchen sources brewer water_ml', False),
            ('kitchen.Policy scenes kitchen sources brewer template', 'lamp'),
            ('kitchen.Policy scenes kitchen sources brewer ambiguous', 1),
            ('kitchen.Policy scenes kitchen sources brewer writes', ['characters']),
            ('kitchen.Map scenes kitchen details', {}),
        ]:
            with self.subTest(path=path, value=value):
                root, entries = self.unbound()
                ref, *parents, last = path.split()
                target = entries[ref]['data']
                for field in parents:
                    target = target[field]
                target[last] = value
                with self.assertRaises(ValueError):
                    building_catalog.initialize(root)
                self.assertNotIn('building', root['resources'])

    def test_rejects_duplicate_binding_and_non_native_domain(self):
        root, entries = self.unbound()
        entries['kitchen.Duplicate'] = entries['kitchen.Binding']
        with self.assertRaisesRegex(ValueError, '重复绑定'):
            building_catalog.initialize(root)
        del entries['kitchen.Duplicate']
        root['evolution'] = {'active': 'dream', 'facets': {'dream': {'layer': 'other'}},
                             'layers': {'other': {'space': 'graph'}}}
        with self.assertRaisesRegex(ValueError, '非原生'):
            building_catalog.initialize(root)
