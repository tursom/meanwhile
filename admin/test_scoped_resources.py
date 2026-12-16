"""Local management and closed engine lookups with two independent temporary user roots."""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException, Request

from story_server import ROOT
from admin import routes
import author_types
import resource_catalog
import resource_library as library
import setting
from test_package_fixtures import manifest, resource
from user_scope import UserStorage, bind


class ScopedResources(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.content = self.tmp / 'public/content'
        shutil.copytree(ROOT / 'content/narrative', self.content / 'narrative')
        self.enterContext(patch.object(library, 'CONTENT', self.content))
        self.enterContext(patch.object(resource_catalog, 'ROOT', self.content))
        self.addCleanup(library._prepared.cache_clear)
        self.a = self.user('alice')
        self.b = self.user('bob')

    def user(self, uid, role='user', kind='session', features=()):
        accounts = SimpleNamespace(root=self.tmp, deployment_id='test', guard=nullcontext)
        principal = SimpleNamespace(deployment_id='test', user_id=uid, role=role, kind=kind)
        return UserStorage(accounts, principal, frozenset(features))

    @contextmanager
    def status(self, status):
        with self.assertRaises(HTTPException) as caught:
            yield
        self.assertEqual(caught.exception.status_code, status, caught.exception.detail)

    def write(self, owner, data):
        path = owner.private / data['id'] / 'package.yaml'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def create(self, view, name='mine'):
        return routes.api_create_package(routes.PackageCreateBody(revision=view['revision'], name=name))

    def test_publication_precedes_resource_and_engine_locks(self):
        order = []

        @contextmanager
        def record(name):
            order.append(name)
            yield
            order.append('/' + name)

        self.a.accounts.guard = lambda principal: record('authorization')
        with (bind(self.a), patch.object(routes, 'engine_lock', record('engine')),
              patch.object(library, 'scoped_manifests', return_value=record('resources')),
              patch.object(routes.bridge, 'create_new_save', return_value={})):
            routes.api_create_save(routes.CreateSaveBody(name='slot', story_id='id', revision='expected'))
        self.assertEqual(order, ['authorization', 'resources', 'engine', '/engine', '/resources', '/authorization'])

    def test_revision_rechecked_at_author_publication(self):
        with bind(self.a):
            with library.scoped_manifests() as revision:
                self.assertEqual(set(setting.library()['packages']), {'narrative'})
                with bind(self.b), self.assertRaises(ValueError):
                    setting.library()
            self.create(routes.api_resources())
            with self.assertRaises(routes.bridge.engine_story.VersionConflict), library.scoped_manifests(revision):
                self.fail('a stale author preview must not reach publication')

    def test_revisions_ignore_legacy_root_and_other_users(self):
        legacy = self.content.parent / 'player_content/forbidden/package.yaml'
        legacy.parent.mkdir(parents=True)
        legacy.write_text('bad: [')
        with bind(self.a):
            a = routes.api_resources()
        with bind(self.b):
            b = routes.api_resources()
            self.assertNotEqual(a['revision'], b['revision'])
            with self.status(409):
                self.create(a)
            own = self.create(b)
            key = own['created_package']
            self.assertIn(key, resource_catalog.load()['packages'])
            self.assertIn(key, resource_catalog.load(root=self.content, private_root=self.b.private)['packages'])
        with bind(self.a):
            self.assertEqual(routes.api_resources(), a)
            self.assertNotIn(key, resource_catalog.load()['packages'])
            with self.assertRaises(ValueError):
                resource_catalog.load(root=self.content, private_root=self.b.private)
            with self.status(404):
                routes.api_delete_package(key, [f'"{a["revision"]}"'])
        self.assertTrue((self.b.private / key / 'package.yaml').is_file())

    def test_public_edit_requires_session_admin_feature_and_only_public_sources(self):
        with bind(self.a):
            view = routes.api_resources()
        raw = view['manifests']['narrative']['raw'] + '\n# public\n'
        edit = routes.PackageEditBody(revision=view['public_revision'], raw=raw)
        for user in (self.user('admin', 'admin'), self.user('admin', 'admin', 'manage', ['public_edit']),
                     self.user('alice', features=['public_edit'])):
            with bind(user):
                for fn in (routes.api_validate_package, routes.api_save_package):
                    with self.status(403):
                        fn('narrative', edit)
        admin = self.user('admin', 'admin', features=['public_edit'])
        with bind(admin):
            # Even a broken private library must neither participate nor block publication.
            self.write(admin, {'id': resource_catalog.player_id(str(uuid4()))})
            with self.status(409):
                routes.api_save_package('narrative', edit.model_copy(update={'revision': view['revision']}))
            request = Request({'type': 'http'})
            updated = routes.api_save_package('narrative', edit, request)
            self.assertTrue(request.state.public_change)
            self.assertEqual(set(updated['packages']), {'narrative'})
            with self.status(409):
                routes.api_save_package('narrative', edit)
        with bind(self.a):
            self.assertNotEqual(view['revision'], routes.api_resources()['revision'])
            with self.status(409):
                self.create(view)

    def test_delete_preconditions_and_reverse_dependencies(self):
        with bind(self.a):
            first = self.create(routes.api_resources())
            key = first['created_package']
            second = self.create(first)
            child = second['created_package']
            draft = second['manifests'][child]['data']
            draft['requires'] = {key: '1.0.0'}
            latest = routes.api_save_package(child, routes.PackageEditBody(revision=second['revision'],
                                                                           raw=json.dumps(draft)))
            tag = f'"{latest["revision"]}"'
            for value, code in [(None, 428), (['*'], 400), ([tag[1:-1]], 400), (['W/' + tag], 400),
                                ([tag, tag], 400), ([tag + ', ' + tag], 400), (['"stale"'], 412), ([tag], 409)]:
                with self.status(code):
                    routes.api_delete_package(key, value)
            with self.status(403):
                routes.api_delete_package('narrative', [tag])
            self.assertEqual(routes.api_resources(), latest)
            with patch.object(UserStorage, 'reserve', side_effect=AssertionError('delete must not reserve')):
                after = routes.api_delete_package(child, [tag])
                routes.api_delete_package(key, [f'"{after["revision"]}"'])
            self.assertFalse(list(self.a.private.iterdir()))

    def test_profile_selectors_never_open_unscoped_workshop(self):
        with bind(self.a), patch.object(routes, 'database', side_effect=AssertionError('legacy workshop')):
            for profile, lock, rev, code in [('p', None, None, 400), (None, 'l', None, 400),
                                             ('p', 'l', 'r', 400), ('p', 'l', None, 403)]:
                with self.status(code):
                    routes.api_list_stories(profile, lock, rev)
                with self.status(code):
                    routes.api_create_save(routes.CreateSaveBody(name='test', story_id='test', profile_id=profile,
                                                               lock_id=lock, revision=rev))
            with self.status(400):
                routes.api_create_save(routes.CreateSaveBody(name='test', story_id='test'))

    def test_same_story_and_slot_revisions_presets_and_frozen_catalog(self):
        raw = (ROOT / 'content/daycare/package.yaml').read_text(encoding='utf-8')
        key = resource_catalog.player_id(resource_catalog.parse_manifest(raw)['package_id'])
        data = resource_catalog.parse_manifest(raw.replace('daycare', key).replace('guihua-lane', key))
        for owner in (self.a, self.b):
            next(r for r in data['resources'] if r['type'] == 'narrative.Story')['data']['name'] = owner.user_id
            self.write(owner, data)
        with patch.object(resource_catalog, 'load', side_effect=AssertionError('unscoped disk access')):
            for owner in (self.a, self.b, self.a):
                with bind(owner):
                    listing = routes.api_list_stories()
                    self.assertEqual(listing['items'][0]['name'], owner.user_id)
                    self.assertEqual(listing['revision'], routes.api_story_form(key)['revision'])
                    self.assertEqual(listing['revision'], routes.api_casting_options(key)['revision'])
            for owner in (self.a, self.b):
                with bind(owner):
                    self.assertEqual(routes.api_list_saves()['saves'], [])
                    self.assertEqual(routes.api_list_casting_presets()['presets'], {})
                    routes.api_save_casting_preset(routes.CastingPresetBody(name='same', casting={}))
                    preview = routes.api_preview_casting(key, routes.CastingPreviewBody(preset='same'))
                    new = routes.CreateSaveBody(name='same', story_id=key, preset='same', seed=preview['seed'],
                                                revision=preview['revision'], preset_digest=preview['preset_digest'])
                    with self.status(400):
                        routes.api_create_save(new.model_copy(update={'preset_digest': None}))
                    routes.api_save_casting_preset(routes.CastingPresetBody(name='same', casting={'control': 'child'},
                                                                          overwrite=True))
                    with self.status(409):
                        routes.api_create_save(new)
                    new.preset = new.preset_digest = None
                    self.create(routes.api_resources())
                    with self.status(409):
                        routes.api_create_save(new)
                    new.revision = routes.api_resources()['revision']
                    result = routes.api_create_save(new)
                    self.assertTrue(result['active'])
                    routes.api_delete_package(key, [f'"{new.revision}"'])
                    frozen = routes.api_get_save('same')['head_detail']['snapshot']['resources']['catalog']
                    self.assertEqual(frozen['resources'][key + '.Story']['data']['name'], owner.user_id)

    def test_type_install_closes_ir_dependencies_and_binds_approval(self):
        shutil.copytree(ROOT / 'content/daycare', self.content / 'daycare')
        ids = [str(uuid4()) for _ in range(2)]
        top, dep = [resource_catalog.player_id(uid) for uid in ids]
        for name, uid in zip((top, dep), ids):
            ir = {'ir': 'story.types/1', 'id': name, 'version': '1.0.0', 'definitions': {},
                  'requires': {dep: '1.0.0'} if name == top else {}}
            data = manifest(name, resource(name + '.Types', 'core.TypePackage', ir), ids={name: uid})
            self.write(self.a, data)
            if name == top:
                self.write(self.b, data)
        op = {'op': 'install_types', 'packages': [top]}
        with bind(self.a), self.status(409):
            tag = routes.api_resources()['revision']
            routes.api_delete_package(dep, [f'"{tag}"'])
        with bind(self.a), library.scoped_manifests():
            original = routes.bridge.engine_state.initial(story_id='daycare')
            first = deepcopy(original)
            author_types.install(first, op)
        with bind(self.b), library.scoped_manifests(), patch.object(resource_catalog, 'load', side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, dep):
                author_types.install(deepcopy(original), op)
        data['resources'][0]['data']['definitions'] = {'types': {dep + '.Level': {'base': 'core.Integer'}}}
        self.write(self.a, data)
        with bind(self.a), library.scoped_manifests():
            second = deepcopy(original)
            author_types.install(second, op)
        self.assertNotEqual(first['resources']['catalog']['type_installs'][dep],
                            second['resources']['catalog']['type_installs'][dep])
