from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

import resource_catalog as catalog
from test_package_fixtures import manifest, package_uuid, resource


FOREST_A = 'peoktbn36czmd3jbt6nczkpowsq'
FOREST_B = 'p5fuutkxn7nko7odlrwbbvpnpyi'
FOREST_LIBRARY = 'ptcb7g3i2vfkwde2zuxmqninbbe'
ADDON = 'pieqnfckusbmkhg3f2ge2qd2hse'
PLAYER_IDS = {
    FOREST_A: '239530b7-7e16-583d-a433-f345953dd694',
    FOREST_B: 'e96949aa-edfb-54ef-b86b-8d821abdafc2',
    FOREST_LIBRARY: '9883f36d-1aa9-5561-9359-a5d906a1a109',
    ADDON: '4120d289-5490-58a3-9b65-d189a80f4791',
}


def package(name, *resources, **requires):
    return manifest(name, *resources, requires=requires, ids=PLAYER_IDS)


def declaration(fields, **extra):
    return resource('base.Note', 'core.ResourceType', {'fields': fields, **extra})


class ResourceCatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'content'

    def write(self, manifest, *, player=False):
        root = self.root.parent / 'player_content' if player else self.root
        path = root / manifest['id'] / 'package.yaml'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding='utf-8')
        return path

    def load(self, *manifests):
        return catalog.load(root=self.root, overrides={m['id']: m for m in manifests})

    def assert_invalid_manifest(self, entry, error):
        key = entry['id']
        path = self.write(entry, player=key in PLAYER_IDS)
        with patch.object(catalog, 'ROOT', self.root):
            for source, load in (
                ('parse', lambda: catalog.parse_manifest(path.read_text(encoding='utf-8'))),
                ('disk', lambda: catalog.load([key])),
                ('override', lambda: catalog.load([key], overrides={key: entry})),
                ('closed', lambda: catalog.load_closed({key: entry})),
            ):
                with self.subTest(source=source), self.assertRaisesRegex(ValueError, error):
                    load()

    def test_player_group_from_domain_and_author_id(self):
        # Even a formerly valid author group is not an identity in v2.
        self.assert_invalid_manifest(dict(package(FOREST_A), group='org.example.mods.akqzomwphcfkrjvut'), 'group')
        for key, uid in PLAYER_IDS.items():
            with self.subTest(uid=uid):
                self.assertEqual(catalog.player_id(uid), key)
                self.assertRegex(key, r'^p[a-z2-7]{26}$')

    def test_player_packages_share_local_names_without_shadowing_or_leaking(self):
        self.enterContext(patch.object(catalog, 'ROOT', self.root))
        self.write(package('base', declaration({'title': {'type': 'text'}})))
        self.assertEqual(list(catalog.load()['packages']), ['base'])
        self.assertFalse((self.root.parent / 'player_content').exists())
        forests = (FOREST_A, FOREST_B, FOREST_LIBRARY)
        for key in forests:
            note = resource(f'{key}.Note', 'base.Note', {'title': key})
            self.write(dict(package(key, note, base='1.0.0'), name='forest'), player=True)
        result = catalog.load()
        for key in forests:
            self.assertEqual(result['packages'][key]['name'], 'forest')
            self.assertEqual(result['packages'][key]['package_id'], PLAYER_IDS[key])
            self.assertEqual(result['resources'][f'{key}.Note']['data']['title'], key)
        selected = catalog.load([FOREST_A])
        self.assertEqual(set(selected['packages']), {'base', FOREST_A})
        self.assertEqual(selected['packages'][FOREST_A], result['packages'][FOREST_A])
        self.assertEqual(list(catalog.load(root=self.root)['packages']), ['base'])

        copy = resource(f'{ADDON}.Copy', 'base.Note', {}, extends=f'{FOREST_B}.Note')
        addon = package(ADDON, copy, base='1.0.0', **{FOREST_B: '1.0.0'})
        self.write(addon, player=True)
        selected = catalog.load([ADDON])
        self.assertEqual(set(selected['packages']), {'base', FOREST_B, ADDON})
        self.assertEqual(selected['packages'][ADDON]['dependency_ids'][FOREST_B], PLAYER_IDS[FOREST_B])
        self.assertEqual(selected['resources'][f'{ADDON}.Copy']['data']['title'], FOREST_B)
        with self.assertRaisesRegex(ValueError, '缺少依赖'):
            catalog.load_closed({ADDON: addon})
        self.write(package('other', **{FOREST_B: '1.0.0'}))
        with self.assertRaisesRegex(ValueError, '不能依赖玩家包'):
            catalog.load(['other'])

    def test_player_manifest_and_requested_coordinates_must_match(self):
        self.enterContext(patch.object(catalog, 'ROOT', self.root))
        for other in (FOREST_B, FOREST_LIBRARY):
            with self.subTest(other=other):
                self.assert_invalid_manifest(dict(package(FOREST_A), package_id=PLAYER_IDS[other]), 'package_id')
        path = self.write(package(FOREST_A), player=True)
        path.write_text(yaml.safe_dump(package(FOREST_B)), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '目录名'):
            catalog.load([FOREST_A])
        with self.assertRaisesRegex(ValueError, '组合不符'):
            catalog.load_closed({FOREST_A: package(FOREST_B)})
        self.write(package(FOREST_A), player=True)
        for old in ('org.example.mods.akqzomwphcfkrjvut:forest', 'org.example.mods.akqzomwphcfkrjvut:forest:1.0.0'):
            with self.subTest(old=old), self.assertRaisesRegex(ValueError, '资源包名'):
                catalog.load([old])
        addon = package(ADDON, **{FOREST_A: '1.0.1'})
        with self.assertRaisesRegex(ValueError, '版本'):
            catalog.load([ADDON], overrides={ADDON: addon})
        addon['requires'][FOREST_A] = '1.0.0'
        addon['dependency_ids'][FOREST_A] = PLAYER_IDS[FOREST_B]
        with self.assertRaisesRegex(ValueError, 'dependency_ids'):
            catalog.load([ADDON], overrides={ADDON: addon})

    def test_player_source_and_id_validation(self):
        self.enterContext(patch.object(catalog, 'ROOT', self.root))
        uid = PLAYER_IDS[FOREST_A]
        for bad in (None, 1, '', FOREST_A, uid.upper(), uid.replace('-', ''), '{' + uid + '}', 'urn:uuid:' + uid,
                    uid[:-1], uid + 'a', uid[:-1] + 'g', '../b'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                catalog.player_id(bad)
        for name in (FOREST_A[:-1], FOREST_A + 'a', FOREST_A[:-1] + '8', 'local__forest'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, '不能覆盖内置包'):
                catalog.workspace_namespace(name, player=True)
            self.assertIsNone(catalog.workspace_namespace(name, player=False))
        self.write(package('base'))
        misplaced = self.write(package('base'), player=True)
        with self.assertRaisesRegex(ValueError, '不能覆盖内置包'):
            catalog.load()
        self.assertEqual(catalog.load(['base']), self.load())
        misplaced.unlink()
        self.write(package(FOREST_A))
        with self.assertRaisesRegex(ValueError, '移至 player_content'):
            catalog.load()

    def test_player_root_rejects_links_even_for_direct_loading(self):
        self.enterContext(patch.object(catalog, 'ROOT', self.root))
        self.write(package('base'))
        try:
            (self.root.parent / 'player_content').symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        for names in (None, [FOREST_A]):
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, '符号链接'):
                catalog.load(names)

    def test_player_story_and_world_slugs_are_scoped_to_package(self):
        self.enterContext(patch.object(catalog, 'ROOT', self.root))
        self.write(package('narrative', *(resource('narrative.' + kind, 'core.ResourceType',
                           {'fields': {'slug': {'type': 'text'}}}) for kind in ('World', 'Story'))))
        world = resource(f'{FOREST_A}.World', 'narrative.World', {'slug': FOREST_A})
        story = resource(f'{FOREST_A}.Story', 'narrative.Story', {'slug': FOREST_A})
        manifest = package(FOREST_A, world, story, narrative='1.0.0')
        self.write(manifest, player=True)
        catalog.load()
        for item in (world, story):
            for slug in ('forest', FOREST_B, FOREST_LIBRARY, FOREST_B + '__winter', FOREST_A + '__',
                         FOREST_A + '__' + 'x' * 22):
                item['data']['slug'] = slug
                with self.subTest(item=item['id'], slug=slug), self.assertRaisesRegex(ValueError, '短名'):
                    catalog.load(overrides={FOREST_A: manifest})
            item['data']['slug'] = f'{FOREST_A}__winter'
        catalog.load(overrides={FOREST_A: manifest})
        manifest['resources'].append(resource(f'{FOREST_A}.Other', story['type'], deepcopy(story['data'])))
        with self.assertRaisesRegex(ValueError, '重复.*短名'):
            catalog.load(overrides={FOREST_A: manifest})

    def test_discovery_and_dependency_closure(self):
        empty = {'packages': {}, 'resources': {}, 'references': {}}
        self.assertEqual(self.load(), empty)
        for manifest in [package('life', base='1.0.0'), package('base', common='1.0.0'),
                         package('common'), package('other')]:
            self.write(manifest)
        (self.root / 'scratch').mkdir()
        with patch.object(catalog, 'ROOT', self.root):
            self.assertEqual(set(catalog.load()['packages']), {'life', 'base', 'common', 'other'})
            self.assertEqual(catalog.load([]), empty)
            self.write(package('other')).write_text('[bad yaml', encoding='utf-8')
            self.assertEqual(list(catalog.load(['life', 'life'])['packages']), ['common', 'base', 'life'])
            with self.assertRaises(ValueError):
                catalog.load()

    def test_overrides_and_digest_are_for_the_whole_source_manifest(self):
        original = package('base', resource('base.Old', 'core.Rule', {}))
        path = self.write(original)
        before = path.read_bytes()
        source = package('base', declaration({'title': {'type': 'text', 'default': '初稿'}}))
        child = package('life', resource('life.Page', 'base.Note', {}), base='1.0.0')
        draft = {'base': source, 'life': child}
        saved = deepcopy(draft)
        resolved = catalog.load(['life'], self.root, overrides=draft)
        self.assertEqual(resolved, self.load(source, child))
        self.assertEqual(set(resolved['resources']), {'life.Page', 'base.Note'})
        self.assertEqual(resolved['resources']['life.Page']['data'], {'title': '初稿'})
        self.assertEqual(resolved, json.loads(json.dumps(resolved, allow_nan=False)))
        encoded = json.dumps(source, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
        self.assertEqual(resolved['packages']['base'], {
            'package_id': source['package_id'], 'version': '1.0.0', 'requires': {}, 'dependency_ids': {},
            'digest': hashlib.sha256(encoded).hexdigest()})
        self.assertEqual(resolved['packages']['life']['dependency_ids'], {'base': source['package_id']})
        self.assertEqual(path.read_bytes(), before)
        self.assertIn('base.Old', self.load()['resources'])
        resolved['packages']['life']['requires'].clear()
        resolved['packages']['life']['dependency_ids'].clear()
        resolved['resources']['base.Note']['data']['fields'].clear()
        self.assertEqual(draft, saved)
        self.write(source)
        self.assertEqual(self.load(child), self.load(source, child))
        with self.assertRaises(ValueError):
            catalog.load(root=self.root, overrides={'base': {'resources': []}})

    def test_inheritance_defaults_and_direct_links(self):
        note = declaration({
            'body': {'type': 'text', 'label': '正文', 'required': True},
            'tags': {'type': 'texts', 'default': ['街景']},
            'rank': {'type': 'integer', 'min': 0, 'max': 2, 'options': [0, 2], 'default': 0},
            'open': {'type': 'boolean', 'default': False, 'required': True},
            'style': {'type': 'object'},
            'see': {'type': 'ref', 'target': 'base.Note'},
        }, projection={'text': 'body', 'keywords': 'tags', 'priority': -1},
            editor=[{'title': '显示', 'fields': ['body', 'tags']}])
        first = resource('base.First', 'base.Note', {'body': '雨', 'style': {'ink': {'a': 1, 'b': 2}}},
                         metadata={'name': '雨巷', 'tags': ['初版'], 'description': '背景'})
        second = resource('life.Second', 'base.Note', {'rank': 2, 'style': {'ink': {'b': 3}},
                                                       'see': 'life.Third'}, extends='base.First')
        third = resource('life.Third', 'base.Note', {'body': '晴', 'tags': [], 'see': 'life.Second'},
                         extends='life.Second')
        self.write(package('base', first, note))
        self.write(package('life', third, second, base='1.0.0'))
        result = self.load()
        items = result['resources']
        self.assertEqual(items['life.Third']['data'], {'rank': 2, 'style': {'ink': {'a': 1, 'b': 3}},
                         'open': False, 'tags': [], 'body': '晴', 'see': 'life.Second'})
        self.assertNotIn('metadata', items['life.Second'])
        self.assertEqual(items['life.Second']['extends'], 'base.First')
        self.assertEqual(items['base.First']['data']['rank'], 0)
        self.assertEqual(result['references'], {'base.Note': ['base.Note'], 'base.First': ['base.Note'],
                         'life.Second': ['base.First', 'base.Note', 'life.Third'],
                         'life.Third': ['base.Note', 'life.Second']})
        self.assertEqual(catalog.referrers(result, 'base.First'), ['life.Second'])
        items['life.Second']['data']['tags'].clear()
        items['life.Second']['data']['style']['ink'].clear()
        self.assertEqual(items['base.First']['data']['tags'], ['街景'])
        self.assertEqual(items['base.First']['data']['style']['ink'], {'a': 1, 'b': 2})

    def test_type_inheritance_ref_options_and_defaults(self):
        field = {'type': 'ref', 'target': 'core.Action', 'default': 'base.A', 'options': ['base.A', 'base.B']}
        sub = resource('base.Sub', 'core.ResourceType', {'fields': {'use': {'required': True}}},
                       extends='base.Note')
        result = self.load(package('base', sub, declaration({'use': field}),
                                   resource('base.A', 'core.Action', {}), resource('base.B', 'core.Action', {}),
                                   resource('base.One', 'base.Sub', {})))
        self.assertEqual(result['resources']['base.One']['data'], {'use': 'base.A'})
        self.assertEqual(result['references']['base.One'], ['base.A', 'base.Sub'])
        self.assertEqual(result['references']['base.Sub'], ['base.A', 'base.B', 'base.Note'])

    def test_domain_builtins_are_opaque(self):
        data = {'foreign': 'missing.Item', 'nested': [None, {'test': False}, 1.5]}
        kinds = ['System', 'Action', 'Rule', 'Archetype', 'TypePackage', 'RuleSet']
        items = [resource('base.' + kind, 'core.' + kind, data) for kind in kinds]
        result = self.load(package('base', *items))
        self.assertEqual(list(result['resources'].values()), items)
        self.assertFalse(any(result['references'].values()))

    def test_missing_version_and_dependency_cycles(self):
        for manifests in [(package('life', base='1.0.0'),), (package('life', life='1.0.0'),),
                          (package('life', base='1.0.0'), package('base', life='1.0.0')),
                          (package('life', base='1.0.1'), package('base')),
                          (package('life', base='*'), package('base'))]:
            with self.subTest(manifests=manifests), self.assertRaises(ValueError):
                self.load(*manifests)

    def test_unrelated_and_transitive_packages_do_not_grant_access(self):
        other = package('other', resource('other.A', 'core.Action', {}),
                        resource('other.T', 'core.ResourceType', {'fields': {}}))
        base = package('base', declaration({'use': {'type': 'ref'}}), other='1.0.0')
        cases = [resource('life.A', 'other.T', {}), resource('life.A', 'core.Action', {}, extends='other.A'),
                 resource('life.A', 'base.Note', {'use': 'other.A'})]
        for attrs in [{'target': 'other.T'}, {'default': 'other.A'}, {'options': ['other.A']}]:
            cases.append(resource('life.T', 'core.ResourceType', {'fields': {'x': {'type': 'ref', **attrs}}}))
        for item in cases:
            life = package('life', item, base='1.0.0')
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, '直接依赖'):
                self.load(base, other, life)
            life['requires']['other'] = '1.0.0'
            life['dependency_ids']['other'] = other['package_id']
            self.load(base, other, life)

    def test_missing_wrong_kind_duplicate_or_cyclic(self):
        a = resource('base.A', 'core.Action', {})
        for items in [[a, a], [resource('wrong.A', 'core.Action', {})],
                      [resource('base.B', 'core.Missing', {})], [resource('base.B', 'base.Unknown', {})],
                      [a, resource('base.B', 'base.A', {})], [a, resource('base.B', 'core.Rule', {}, extends='base.A')],
                      [resource('base.A', 'core.Action', {}, extends='base.Gone')],
                      [dict(a, extends='base.B'), resource('base.B', 'core.Action', {}, extends='base.A')],
                      [a, declaration({'x': {'type': 'ref', 'target': 'base.A'}})],
                      [a, declaration({'x': {'type': 'ref', 'target': 'core.Rule', 'default': 'base.A'}})],
                      [a, declaration({'x': {'type': 'ref', 'target': 'core.Rule'}}),
                       resource('base.B', 'base.Note', {'x': 'base.A'})]]:
            with self.subTest(items=items), self.assertRaises(ValueError):
                self.load(package('base', *items))

    def test_invalid_declarations_even_without_instances(self):
        for spec in [None, {}, {'type': 'string'}, {'type': 'text', 'other': 1}, {'type': 'text', 'label': 1},
                     {'type': 'boolean', 'required': 1}, {'type': 'integer', 'min': False},
                     {'type': 'integer', 'min': 3, 'max': 2}, {'type': 'text', 'min': 1},
                     {'type': 'integer', 'min': 2, 'default': 1}, {'type': 'integer', 'options': [False]},
                     {'type': 'boolean', 'default': None}, {'type': 'text', 'options': []},
                     {'type': 'text', 'options': ['a', 'a']}, {'type': 'text', 'options': ['a'], 'default': 'b'},
                     {'type': 'text', 'target': 'core.Action'}, {'type': 'ref', 'target': 'base.Missing'},
                     {'type': 'ref', 'default': 'base.Missing'}, {'type': 'ref', 'options': ['base.Missing']}]:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.load(package('base', declaration({'x': spec})))
        fields = {'title': {'type': 'text'}, 'tags': {'type': 'texts'}}
        for attrs in [{'unexpected': True}, {'projection': {}}, {'projection': {'text': 'tags'}},
                      {'projection': {'text': 'title', 'keywords': 'title'}},
                      {'projection': {'text': 'title', 'priority': True}}, {'projection': {'text': 'missing'}},
                      {'editor': [{'title': '组', 'fields': ['missing']}]},
                      {'editor': [{'title': '组', 'fields': ['title', 'title']}]}, {'editor': [{'fields': ['title']}]}]:
            with self.subTest(attrs=attrs), self.assertRaises(ValueError):
                self.load(package('base', declaration(fields, **attrs)))

    def test_instances_use_exact_types_and_bounds(self):
        for spec, value in [({'type': 'integer'}, True), ({'type': 'integer'}, 1.0),
                            ({'type': 'object', 'options': [{'x': 1}]}, {'x': True}),
                            ({'type': 'integer', 'max': 3}, 4), ({'type': 'boolean'}, 0),
                            ({'type': 'text'}, None), ({'type': 'texts'}, ['x', 1]), ({'type': 'object'}, []),
                            ({'type': 'text', 'options': ['a']}, 'b'), ({'type': 'ref'}, 'base.Missing')]:
            with self.subTest(spec=spec, value=value), self.assertRaises(ValueError):
                self.load(package('base', declaration({'x': spec}), resource('base.A', 'base.Note', {'x': value})))
        for data in [{}, {'x': 'x', 'y': 'y'}]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.load(package('base', declaration({'x': {'type': 'text', 'required': True}}),
                                  resource('base.A', 'base.Note', data)))

    def test_manifest_and_resource_shapes_are_closed_json_objects(self):
        original = package('base')
        for changes in [{'id': 'other'}, {'version': '1.0'}, {'version': 1}, {'requires': None},
                        {'extra': 1}, {'resources': {}}, {'resources': ['other.yaml']}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                catalog.load(root=self.root, overrides={'base': original | changes})
        item = resource('base.A', 'core.System', {})
        for changes in [{'id': 'A'}, {'id': 'base.X.Y'}, {'type': 'System'}, {'extends': ['base.A']},
                        {'metadata': {'tags': [1]}}, {'metadata': {'title': 'bad'}}, {'extra': 1},
                        {'data': []}, {'data': {1: 'x'}}, {'data': {'x': float('inf')}}, {'data': {'x': (1,)}}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load(package('base', item | changes))

    def test_v2_identity_and_version_fields_on_every_input_path(self):
        item = resource('base.A', 'core.System', {})
        original = package('base', item)
        for key in ('format', 'package_id'):
            bad = deepcopy(original)
            del bad[key]
            self.assert_invalid_manifest(bad, 'meanwhile.package/2' if key == 'format' else key)
        self.assert_invalid_manifest(dict(original, format='meanwhile.package/1'), 'meanwhile.package/2')
        for key in ('resource_id', 'resource_version'):
            bad = deepcopy(original)
            del bad['resources'][0][key]
            self.assert_invalid_manifest(bad, key)
        uid = item['resource_id']
        for bad in (None, 1, uid.upper(), uid.replace('-', ''), uid[:-1] + 'g'):
            with self.subTest(bad=bad):
                self.assert_invalid_manifest(dict(original, package_id=bad), 'package_id')
                self.assert_invalid_manifest(package('base', dict(item, resource_id=bad)), 'resource_id')
        for bad in (1, '1.0', '01.0.0', '*'):
            with self.subTest(bad=bad):
                self.assert_invalid_manifest(package('base', dict(item, resource_version=bad)), 'resource_version')
        self.assert_invalid_manifest(package('base', dict(item, coexistence='other')), 'coexistence')
        other = resource('base.B', 'core.System', {})
        self.assert_invalid_manifest(package('base', item, dict(other, resource_id=uid)), '重复')
        self.assert_invalid_manifest(package('base', item, dict(other, id=item['id'])), '重复')
        for policy in ('parallel', 'singleton'):
            entry = dict(item, resource_version='2.3.4', coexistence=policy)
            valid = package('base', entry)
            self.write(valid)
            self.assertEqual(self.load()['resources']['base.A'], entry)
            self.assertEqual(catalog.load_closed({'base': valid}), self.load(valid))

    def test_dependency_ids_bind_exactly_the_declared_packages(self):
        base = package('base')
        child = package('life', base='1.0.0')
        missing = deepcopy(child)
        del missing['dependency_ids']
        self.assert_invalid_manifest(missing, 'dependency_ids')
        for ids in ({}, {'other': base['package_id']}, {'base': base['package_id'].upper()},
                    {'base': base['package_id'], 'other': package_uuid('other')}):
            with self.subTest(ids=ids):
                self.assert_invalid_manifest(dict(child, dependency_ids=ids), 'dependency_ids')
        self.write(base)
        self.write(child)
        self.assertEqual(self.load(), catalog.load_closed({'base': base, 'life': child}))
        for bad, error in ((dict(child, dependency_ids={'base': package_uuid('other')}), 'dependency_ids'),
                           (dict(child, package_id=base['package_id']), '重复')):
            with self.assertRaisesRegex(ValueError, error):
                self.load(bad)
            with self.assertRaisesRegex(ValueError, error):
                catalog.load_closed({'base': base, 'life': bad})
            self.write(bad)
            with self.assertRaisesRegex(ValueError, error):
                self.load()

    def test_yaml_and_preparsed_preview_agree(self):
        raw = '''format: meanwhile.package/2
id: base
package_id: 1586d5fa-1ca3-5dcf-9c42-83d9372d436b
version: 1.0.0
resources:
  - id: base.S
    resource_id: 239530b7-7e16-583d-a433-f345953dd694
    resource_version: 1.0.0
    type: core.System
    data: {active: on, mode: "off", "on": "2025-01-02"}
'''
        path = self.write(package('base'))
        path.write_text(raw, encoding='utf-8')
        self.assertEqual(self.load(), self.load(yaml.safe_load(raw)))
        self.assertEqual(self.load()['packages']['base']['dependency_ids'], {})
        self.assertEqual(self.load()['resources']['base.S']['data'],
                         {'active': True, 'mode': 'off', 'on': '2025-01-02'})

    def test_yaml_rejects_duplicate_keys_and_non_json(self):
        path = self.write(package('base'))
        head = '''format: meanwhile.package/2
id: base
package_id: 1586d5fa-1ca3-5dcf-9c42-83d9372d436b
version: 1.0.0
resources:
- id: base.A
  resource_id: 239530b7-7e16-583d-a433-f345953dd694
  resource_version: 1.0.0
  type: core.System
  data: '''
        path.write_text(head + '{}', encoding='utf-8')
        self.assertEqual(self.load()['resources']['base.A']['data'], {})
        for data in ['{x: {name: a, "name": b}}', '{}\n  id: base.B', '{}\nid: base', '{1: a}',
                     '{d: 2020-01-01}', '{x: .nan}', '{a: &a [1], b: *a}', '{<<: {x: 1}}',
                     '!!set {test: null}', '{}\n---\n{}', '{', '!!python/object:object {}']:
            path.write_text(head + data, encoding='utf-8')
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.load()

    def test_unsafe_paths_and_symlinks(self):
        for name in ['../outside', '/tmp', '..', 'a/b', 'a\\b', 'core', '', 1]:
            for kwargs in [{'names': [name]}, {'overrides': {name: package('base')}},
                           {'overrides': {'base': dict(package('base'), requires={name: '1.0.0'},
                                                       dependency_ids={name: package_uuid('unsafe')})}}]:
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    catalog.load(root=self.root, **kwargs)
        path = self.write(package('base'))
        link = self.root.parent / 'link'
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            catalog.load(root=link)
        outside = self.root.parent / 'outside'
        path.parent.rename(outside)
        path.parent.symlink_to(outside, target_is_directory=True)
        for names in [None, ['base']]:
            with self.assertRaises(ValueError):
                catalog.load(names, self.root)
        path.parent.unlink()
        path.parent.mkdir()
        path.symlink_to(outside / 'package.yaml')
        for names in [None, ['base']]:
            with self.assertRaises(ValueError):
                catalog.load(names, self.root)
