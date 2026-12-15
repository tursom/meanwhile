"""Exercise the management endpoints against private packages."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import ValidationError
import yaml

import story_server  # noqa: F401  (sets up the engine and admin import paths)
from admin import routes
from story_server.test_http import IsolatedHTTP
import resource_catalog
import resource_library as library
import resource_runtime


BASE = '''format: meanwhile.package/2
package_id: 95d0bc2a-4c9c-4961-918d-0d30390c05ac
id: base
version: 1.0.0
resources:
  - id: base.Note
    resource_id: 0fc69f9e-baf7-4198-bfad-38462df420ff
    resource_version: 1.0.0
    type: core.ResourceType
    data:
      fields:
        title: {type: text, required: true}
        cost: {type: integer, default: 0, min: 0}
        source: {type: ref, target: base.Note}
      editor: [{title: 内容, fields: [title]}]
  - id: base.Parent
    resource_id: 50866cd7-a942-4c52-bbb5-d2aa0c731046
    resource_version: 1.0.0
    type: base.Note
    data: {title: 父项}
  - id: base.System
    resource_id: 4841fbe0-2293-4f45-8cc6-2cdd7598ac66
    resource_version: 1.0.0
    type: core.System
    data: {}
'''

LIFE = '''format: meanwhile.package/2
package_id: 36e34847-7ff2-4296-b493-262b8ec1386f
id: life
version: 1.0.0
requires: {base: 1.0.0}
dependency_ids: {base: 95d0bc2a-4c9c-4961-918d-0d30390c05ac}
resources:
  - id: life.Child
    resource_id: e10ace2e-b357-4658-9d62-3a745cc88575
    resource_version: 1.2.0
    coexistence: singleton
    type: base.Note
    extends: base.Parent
    data: {}
  - id: life.Start
    resource_id: db859320-eae8-408f-b253-214fdb73268b
    resource_version: 1.0.0
    type: core.Action
    data: {system: base.System, effects: [{emit: life.Started}]}
'''


class OfflineResourcesHTTP(IsolatedHTTP):
    def test_create_and_edit_without_workshop(self):
        content = Path(self.enterContext(TemporaryDirectory())) / 'content'
        self.enterContext(patch.object(library, 'CONTENT', content))
        self.enterContext(patch.object(routes, 'database', side_effect=AssertionError('unexpected workshop access')))
        path = '/api/v1/resources'
        body = dict(revision=self.call(path, token='admin')['revision'], name='林间药铺')
        self.call(path, body, expected=403)
        for field in ('group', 'author_id', 'namespace', 'origin', 'id', 'package_id', 'raw'):
            self.call(path, {**body, field: 'extra'}, 'admin', 422)
        self.call(path + '/author', token='admin', expected=404)
        self.call(path + '/author', {}, 'admin', 405)
        result = self.call(path, body, 'admin')
        key = result.pop('created_package')
        self.assertEqual(result, self.call(path, token='admin'))
        self.call(path, body, 'admin', 409)
        target = f'{path}/{key}'
        draft = dict(revision=result['revision'], create=True,
                     resource={'id': f'{key}.System', 'type': 'core.System', 'data': {}})
        self.assertTrue(self.call(target + '/validate', draft, 'admin')['valid'])
        self.assertEqual(result, self.call(path, token='admin'))
        saved = self.call(target, draft, 'admin', method='PUT')
        resource, = saved['manifests'][key]['data']['resources']
        self.assertEqual(UUID(resource['resource_id']).version, 4)
        self.assertEqual(resource['resource_version'], '1.0.0')
        self.assertEqual(saved, self.call(path, token='admin'))


class ResourceLibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.tmp / 'content'
        self.players = self.tmp / 'player_content'
        self.enterContext(patch.object(library, 'CONTENT', self.root))
        self.enterContext(patch.object(resource_catalog, 'ROOT', self.root))
        self.base = self.root / 'base/package.yaml'
        self.life = self.root / 'life/package.yaml'
        for path, raw in [(self.base, BASE), (self.life, LIFE)]:
            path.parent.mkdir(parents=True)
            path.write_text(raw, encoding='utf-8', newline='\n')
        self.view = routes.api_resources()
        self.assertTrue(self.view['validation']['valid'], self.view['validation'])

    def body(self, **kwargs):
        return routes.PackageEditBody(revision=self.view['revision'], **kwargs)

    def create(self, name='林间药铺'):
        body = routes.PackageCreateBody(revision=self.view['revision'], name=name)
        return routes.api_create_package(body)

    def create_forest(self):
        self.view = self.create()
        self.key = self.view.pop('created_package')
        self.forest = self.players / self.key / 'package.yaml'

    def test_player_create_edit_reload_and_workshop_snapshot(self):
        builtin = self.view['manifests']['base']
        self.assertEqual((builtin['origin'], builtin['namespace']), ('builtin', None))
        self.assertTrue(routes.api_validate_package('life', self.body(raw=LIFE))['valid'])
        self.assertEqual(library.source_snapshot(), ({'base': BASE, 'life': LIFE}, self.view['revision']))
        self.assertFalse(self.players.exists())

        revision = self.view['revision']
        self.create_forest()
        self.assertEqual(self.view, routes.api_resources())
        self.assertNotEqual(self.view['revision'], revision)
        manifest = self.view['manifests'][self.key]
        self.assertEqual((manifest['origin'], manifest['namespace']), ('player', self.key))
        self.assertEqual(manifest['raw'], self.forest.read_text())
        uid = manifest['data']['package_id']
        self.assertEqual(UUID(uid).version, 4)
        self.assertRegex(self.key, r'^p[a-z2-7]{26}$')
        self.assertEqual(self.key, resource_catalog.player_id(uid))
        self.assertEqual(manifest['data'], {'format': 'meanwhile.package/2', 'package_id': uid, 'id': self.key,
                                            'name': '林间药铺', 'version': '1.0.0', 'requires': {},
                                            'dependency_ids': {}, 'resources': []})
        self.assertNotIn('origin', self.view['packages'][self.key])
        raw = manifest['raw'].replace('林间药铺', '雾中药铺') + '# 本地草稿\n'
        self.assertTrue(routes.api_validate_package(self.key, self.body(raw=raw))['valid'])
        self.assertEqual(self.forest.read_text(), manifest['raw'])
        self.view = routes.api_save_package(self.key, self.body(raw=raw))
        self.assertEqual(self.forest.read_text(), raw)
        self.assertFalse((self.root / self.key).exists())
        self.assertEqual(self.view, routes.api_resources())
        self.assertEqual(library.source_snapshot(),
                         ({'base': BASE, 'life': LIFE, self.key: raw}, self.view['revision']))
        self.view = routes.api_save_package('life', self.body(raw=LIFE + '# 内置'))
        self.assertEqual(self.life.read_text(), LIFE + '# 内置')
        self.assertEqual(self.forest.read_text(), raw)
        self.assertEqual(self.view, routes.api_resources())

    def test_display_name_does_not_select_directory(self):
        for name in ('森', '森' * 64, '../林间 / Forest'):
            self.view = self.create(name)
            key = self.view['created_package']
            self.assertEqual(self.view['packages'][key]['name'], name)
            self.assertTrue((self.players / key / 'package.yaml').is_file())

    def test_reject_invalid_create_and_stale_revision(self):
        for bad in ('', '   ', 'x\ny', 'x\x00', '森' * 65):
            with self.subTest(name=bad), self.assertRaises(HTTPException) as caught:
                self.create(name=bad)
            self.assertEqual(caught.exception.status_code, 400)
        self.assertFalse(self.players.exists())
        created = self.create()
        with self.assertRaises(HTTPException) as caught:
            self.create()
        self.assertEqual(caught.exception.status_code, 409)
        with self.assertRaises(HTTPException) as caught:
            routes.api_save_package('life', self.body(raw=LIFE + '# stale'))
        self.assertEqual(caught.exception.status_code, 409)
        self.view = created
        other = self.create()
        self.assertNotEqual(created['created_package'], other['created_package'])
        self.assertEqual(len(list(self.players.iterdir())), 2)

    def test_raw_completes_new_resource_and_missing_dependency_ids(self):
        self.create_forest()
        draft = yaml.safe_load(self.forest.read_text())
        draft.pop('dependency_ids')
        draft['requires'] = {'base': '1.0.0'}
        draft['resources'].append(dict(id=f'{self.key}.Child', type='base.Note', extends='base.Parent', data={}))
        body = self.body(raw=yaml.safe_dump(draft))
        self.assertTrue(routes.api_validate_package(self.key, body)['valid'])
        self.assertEqual(self.view, routes.api_resources())
        self.view = routes.api_save_package(self.key, body)
        saved = resource_catalog.parse_manifest(self.forest.read_text())
        item, = saved['resources']
        self.assertEqual(UUID(item['resource_id']).version, 4)
        self.assertEqual(item['resource_version'], '1.0.0')
        self.assertEqual(saved['dependency_ids'], {'base': self.view['packages']['base']['package_id']})
        self.assertEqual(self.view, routes.api_resources())

        self.view = self.create()
        other = self.view['created_package']
        draft = self.view['manifests'][other]['data']
        draft['requires'] = {'base': '1.0.0', self.key: '1.0.0'}
        draft['dependency_ids'] = saved['dependency_ids']
        draft['resources'] = [dict(id=f'{other}.Child', type='base.Note', extends=item['id'], data={})]
        result = routes.api_save_package(other, self.body(raw=json.dumps(draft)))
        self.assertEqual(result['packages'][other]['dependency_ids'][self.key], saved['package_id'])
        self.assertEqual(result['referenced_by'][item['id']], [f'{other}.Child'])

    def test_cannot_replace_existing_identities_or_misbind_dependencies(self):
        self.create_forest()
        for key in (self.key, 'life'):
            original = self.view['manifests'][key]['data']
            missing = original.copy()
            del missing['package_id']
            for draft in (missing, dict(original, package_id=str(uuid4()))):
                for method in (routes.api_save_package, routes.api_validate_package):
                    with self.subTest(key=key, method=method), self.assertRaises(HTTPException) as caught:
                        method(key, self.body(raw=json.dumps(draft)))
                    self.assertEqual(caught.exception.status_code, 400)
                    self.assertIn('package_id', caught.exception.detail)
        draft = yaml.safe_load(LIFE)
        draft['resources'][0]['resource_id'] = str(uuid4())
        edits = [dict(resource=draft['resources'][0]), dict(raw=json.dumps(draft)),
                 dict(raw=json.dumps(dict(yaml.safe_load(LIFE), dependency_ids={'base': str(uuid4())})))]
        for edit in edits:
            for method in (routes.api_save_package, routes.api_validate_package):
                with self.subTest(edit=edit, method=method), self.assertRaises(HTTPException) as caught:
                    method('life', self.body(**edit))
                self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.view, routes.api_resources())

    def test_raw_reorder_preserves_resource_identity_and_version_by_id(self):
        draft = yaml.safe_load(LIFE)
        draft['resources'].reverse()
        for item in draft['resources']:
            del item['resource_id'], item['resource_version']
        result = routes.api_save_package('life', self.body(raw=json.dumps(draft)))
        original = self.view['manifests']['life']['data']['resources']
        self.assertEqual(result['manifests']['life']['data']['resources'], original[::-1])
        self.assertEqual(result, routes.api_resources())

    def test_workspace_validation_and_repair_player_source(self):
        self.create_forest()
        raw = LIFE.replace('requires: {base:', f'requires: {{{self.key}: 1.0.0, base:')
        for method in (routes.api_save_package, routes.api_validate_package):
            with self.assertRaises(HTTPException) as caught:
                method('life', self.body(raw=raw))
            self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.life.read_text(), LIFE)
        original = self.forest.read_text()
        self.forest.write_text('id: [')
        self.view = routes.api_resources()
        self.assertFalse(self.view['validation']['valid'])
        self.assertEqual(self.view['manifests'][self.key]['origin'], 'player')
        with self.assertRaises(HTTPException):
            self.create()
        self.assertEqual(list(self.players.iterdir()), [self.forest.parent])
        result = routes.api_save_package(self.key, self.body(raw=original))
        self.assertTrue(result['validation']['valid'])

    def test_cross_root_change_during_validation_aborts_writes(self):
        with patch.object(resource_runtime, 'validate', side_effect=lambda _: self.base.write_text(BASE + '# new')):
            with self.assertRaises(HTTPException) as caught:
                self.create()
        self.assertEqual(caught.exception.status_code, 409)
        self.assertFalse(self.players.exists())
        self.view = routes.api_resources()
        self.create_forest()
        original = self.forest.read_text()
        with patch.object(resource_runtime, 'validate', side_effect=lambda _: self.forest.write_text(original + '# new')):
            with self.assertRaises(HTTPException) as caught:
                routes.api_save_package('life', self.body(raw=LIFE + '# stale'))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.life.read_text(), LIFE)
        self.assertNotEqual(self.view['revision'], routes.api_resources()['revision'])

    def test_concurrent_creators_only_one_wins_same_revision(self):
        def attempt(index):
            try:
                return library.create_package(self.view['revision'], f'森林 {index}')
            except library.RevisionConflict:
                return None

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(attempt, range(9)))
        winner, = [view for view in results if view]
        self.assertIn(winner.pop('created_package'), winner['packages'])
        self.assertEqual(winner, routes.api_resources())
        self.assertEqual(len(list(self.players.iterdir())), 1)

    def test_create_never_claims_existing_folder_or_concurrent_manifest(self):
        uid = uuid4()
        self.enterContext(patch.object(library, 'uuid4', return_value=uid))
        self.forest = self.players / resource_catalog.player_id(str(uid)) / 'package.yaml'
        self.forest.parent.mkdir(parents=True)
        with self.assertRaises(HTTPException) as caught:
            self.create()
        self.assertEqual(caught.exception.status_code, 409)
        self.forest.parent.rmdir()
        publish = library.files.publish_new

        def race(*args):
            self.forest.write_text('other')
            publish(*args)

        with patch.object(library.files, 'publish_new', side_effect=race), self.assertRaises(HTTPException) as caught:
            self.create()
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.forest.read_text(), 'other')
        self.assertEqual(list(self.forest.parent.iterdir()), [self.forest])

    def test_replacement_between_stat_and_open_is_rejected(self):
        replacement = self.tmp / 'replacement'
        replacement.write_bytes(self.base.read_bytes())
        open_file = library.files.open_file

        def swapped(folder, name, flags):
            if name == library.MANIFEST and replacement.exists():
                replacement.replace(self.base)
            return open_file(folder, name, flags)

        with patch.object(library.files, 'open_file', side_effect=swapped), self.assertRaises(HTTPException) as caught:
            routes.api_resources()
        self.assertEqual(caught.exception.status_code, 409)

    def test_player_manifest_replaced_with_identical_bytes_during_validation(self):
        self.create_forest()
        original = self.forest.read_text()
        replacement = self.tmp / 'replacement'
        replacement.write_text(original, newline='\n')
        with patch.object(resource_runtime, 'validate', side_effect=lambda _: replacement.replace(self.forest)):
            with self.assertRaises(HTTPException) as caught:
                routes.api_save_package(self.key, self.body(raw=original + '# new'))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.forest.read_text(), original)
        self.assertEqual(list(self.forest.parent.iterdir()), [self.forest])

    def test_reject_wrong_root_names_and_player_links(self):
        self.create_forest()
        for folder in (self.players / 'base', self.root / self.key):
            folder.mkdir()
            file = folder / 'package.yaml'
            file.write_text(BASE)
            with self.subTest(folder=folder), self.assertRaises(HTTPException):
                routes.api_resources()
            file.unlink()
            folder.rmdir()
        original = self.forest.read_text()
        for path in (self.forest, self.forest.parent, self.players):
            outside = self.tmp / 'outside'
            path.rename(outside)
            path.symlink_to(outside, target_is_directory=outside.is_dir())
            with self.subTest(path=path), self.assertRaises(HTTPException):
                self.create()
            with self.assertRaises(HTTPException):
                routes.api_save_package(self.key, self.body(raw=original + '# new'))
            path.unlink()
            outside.rename(path)
            self.assertEqual(self.forest.read_text(), original)
        (self.tmp / 'hardlink').hardlink_to(self.forest)
        with self.assertRaises(HTTPException):
            routes.api_resources()

    def test_catalog_source_and_reverse_index(self):
        self.assertEqual(self.view['packages']['life']['requires'], {'base': '1.0.0'})
        self.assertEqual(self.view['referenced_by']['base.System'], ['life.Start'])
        self.assertEqual(self.view['referenced_by']['base.Parent'], ['life.Child'])
        self.assertEqual(self.view['resources']['life.Child']['data'], {'title': '父项', 'cost': 0})
        self.assertEqual(self.view['manifests']['life']['data']['resources'][0]['data'], {})
        self.assertEqual(self.view['manifests']['life']['raw'], LIFE)

    def test_raw_preview_save_and_stale_write(self):
        raw = json.dumps(yaml.safe_load(LIFE))
        body = self.body(raw=raw)
        self.assertTrue(routes.api_validate_package('life', body)['valid'])
        self.assertEqual(self.life.read_text(), LIFE)
        result = routes.api_save_package('life', body)
        self.assertEqual(self.life.read_text(), raw)
        self.assertEqual(result, routes.api_resources())
        self.assertNotEqual(result['revision'], body.revision)
        with self.assertRaises(HTTPException) as caught:
            routes.api_save_package('life', self.body(raw=LIFE))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.life.read_text(), raw)
        with self.assertRaises(ValidationError):
            routes.PackageEditBody(raw=LIFE)

    def test_form_update_and_create(self):
        child = self.view['manifests']['life']['data']['resources'][0]
        form = dict(child, metadata={'name': '甲'})
        del form['resource_id'], form['resource_version'], form['coexistence']
        result = routes.api_save_package('life', self.body(resource=form))
        self.assertEqual(result['manifests']['life']['data']['resources'][0], dict(child, metadata={'name': '甲'}))
        self.view = result
        note = {'id': 'life.New', 'type': 'base.Note', 'data': {'title': '乙', 'source': 'life.Child'}}
        self.view = routes.api_save_package('life', self.body(resource=note, create=True))
        created = self.view['manifests']['life']['data']['resources'][-1]
        self.assertEqual(UUID(created['resource_id']).version, 4)
        self.assertEqual(created['resource_version'], '1.0.0')
        self.assertNotIn('resource_id', note)
        self.assertEqual(self.view['referenced_by']['life.Child'], ['life.New'])
        self.assertEqual(resource_catalog.load(root=self.root)['resources'], self.view['resources'])
        for edit in [dict(resource=note, create=True), dict(resource={**note, 'id': 'base.Parent'}),
                     dict(resource={**note, 'id': 'life.Unknown'}), dict(raw=LIFE, resource=note),
                     dict(resource={**note, 'data': {'title': '乙', 'cost': -1}})]:
            with self.subTest(edit=edit), self.assertRaises(HTTPException):
                routes.api_save_package('life', self.body(**edit))
        self.assertEqual(self.view, routes.api_resources())

    def test_reject_invalid_catalog_and_runtime_before_write(self):
        for raw in [LIFE.replace('id: life\n', 'id: other\n'), LIFE + 'id: life\n',
                    LIFE.replace('singleton', 'unknown'), LIFE.replace('1.2.0', '1.2'),
                    LIFE.replace('meanwhile.package/2', 'meanwhile.package/1'),
                    LIFE.replace('1.0.0', '2.0.0'), LIFE.replace('base.System', 'base.Unknown'),
                    LIFE.replace('base.Parent', 'life.Child'), LIFE.replace('life.Started', 'base.Event'),
                    LIFE.replace('id: life\n', 'id: !!str life\n'), 'id: life\nresources: &a [*a]',
                    LIFE.replace('id: life\n', '<<: {id: life}\n')]:
            for method in (routes.api_validate_package, routes.api_save_package):
                with self.subTest(raw=raw, method=method), self.assertRaises(HTTPException) as caught:
                    method('life', self.body(raw=raw))
                self.assertEqual(caught.exception.status_code, 400)
            self.assertEqual(self.life.read_text(), LIFE)
        with self.assertRaises(HTTPException):
            routes.api_save_package('base', self.body(raw=BASE.replace('1.0.0', '2.0.0')))
        self.assertEqual(self.base.read_text(), BASE)

    def test_repair_invalid_source(self):
        self.life.write_text('id: [')
        self.view = routes.api_resources()
        self.assertFalse(self.view['validation']['valid'])
        self.assertEqual(self.view['manifests']['life']['raw'], 'id: [')
        result = routes.api_save_package('life', self.body(raw=LIFE))
        self.assertTrue(result['validation']['valid'])

    def test_dependency_changed_during_validation(self):
        with patch.object(resource_runtime, 'validate', side_effect=lambda _: self.base.write_text(BASE + '# 变更')):
            with self.assertRaises(HTTPException) as caught:
                routes.api_save_package('life', self.body(raw=LIFE + '# 草稿'))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.life.read_text(), LIFE)
        self.assertEqual(list(self.life.parent.iterdir()), [self.life])

    def test_reject_traversal_and_symlinks_at_every_level(self):
        for name in ('', '.', '..', '../life', 'a/b', 'a\\b', '/tmp', 'core', 'life\x00'):
            with self.subTest(name=name), self.assertRaises(HTTPException) as caught:
                routes.api_save_package(name, self.body(raw=LIFE))
            self.assertEqual(caught.exception.status_code, 400)
        for path in (self.life, self.life.parent, self.root):
            outside = self.tmp / 'outside'
            path.rename(outside)
            path.symlink_to(outside, target_is_directory=outside.is_dir())
            with self.subTest(path=path), self.assertRaises(HTTPException):
                routes.api_resources()
            with self.assertRaises(HTTPException):
                routes.api_save_package('life', self.body(raw=LIFE + '# 草稿'))
            path.unlink()
            outside.rename(path)
            self.assertEqual(self.life.read_text(), LIFE)

    def test_package_swapped_for_symlink_during_validation(self):
        outside = self.tmp / 'outside'

        def swap(_):
            self.life.parent.rename(outside)
            self.life.parent.symlink_to(outside, target_is_directory=True)

        with patch.object(resource_runtime, 'validate', side_effect=swap), self.assertRaises(HTTPException):
            routes.api_save_package('life', self.body(raw=LIFE + '# 草稿'))
        self.assertEqual((outside / 'package.yaml').read_text(), LIFE)
        self.assertEqual(len(list(outside.iterdir())), 1)
