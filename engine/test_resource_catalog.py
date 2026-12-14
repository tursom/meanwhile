from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

import resource_catalog as catalog


def package(name, *resources, **requires):
    return {'id': name, 'version': '1.0.0', 'requires': requires, 'resources': list(resources)}


def resource(key, kind, data, **extra):
    return {'id': key, 'type': kind, 'data': data, **extra}


def declaration(fields, **extra):
    return resource('base.Note', 'core.ResourceType', {'fields': fields, **extra})


class ResourceCatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'content'

    def write(self, manifest):
        path = self.root / manifest['id'] / 'package.yaml'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding='utf-8')
        return path

    def load(self, *manifests):
        return catalog.load(root=self.root, overrides={m['id']: m for m in manifests})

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
        self.assertEqual(resolved['packages']['base'], {'version': '1.0.0', 'requires': {},
                                                       'digest': hashlib.sha256(encoded).hexdigest()})
        self.assertEqual(path.read_bytes(), before)
        self.assertIn('base.Old', self.load()['resources'])
        resolved['packages']['life']['requires'].clear()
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

    def test_yaml_and_preparsed_preview_agree(self):
        raw = '''id: base
version: 1.0.0
resources:
  - id: base.S
    type: core.System
    data: {active: on, mode: "off", "on": "2025-01-02"}
'''
        path = self.write(package('base'))
        path.write_text(raw, encoding='utf-8')
        self.assertEqual(self.load(), self.load(yaml.safe_load(raw)))
        self.assertEqual(self.load()['resources']['base.S']['data'],
                         {'active': True, 'mode': 'off', 'on': '2025-01-02'})

    def test_yaml_rejects_duplicate_keys_and_non_json(self):
        path = self.write(package('base'))
        head = 'id: base\nversion: 1.0.0\nresources:\n- id: base.A\n  type: core.System\n  data: '
        for data in ['{x: {name: a, "name": b}}', '{}\n  id: base.B', '{}\nid: base', '{1: a}',
                     '{d: 2020-01-01}', '{x: .nan}', '{a: &a [1], b: *a}', '{<<: {x: 1}}',
                     '!!set {test: null}', '{}\n---\n{}', '{', '!!python/object:object {}']:
            path.write_text(head + data, encoding='utf-8')
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.load()

    def test_unsafe_paths_and_symlinks(self):
        for name in ['../outside', '/tmp', '..', 'a/b', 'a\\b', 'core', '', 1]:
            for kwargs in [{'names': [name]}, {'overrides': {name: package('base')}},
                           {'overrides': {'base': dict(package('base'), requires={name: '1.0.0'})}}]:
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
