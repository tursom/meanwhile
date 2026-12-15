"""End-to-end local Workshop API tests; the registry transport is a disposable fixture."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

from story_server.test_http import IsolatedHTTP
import resource_catalog
import resource_library
from workshop.manager import digest, serialize
from workshop.remote import Registry


BASE = '/api/v1/workshop'
ROOT = 'alice/fantasy@1.0.0'


class WorkshopHTTP(IsolatedHTTP):
    def setUp(self):
        super().setUp()
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, STORY_WORKSHOP_HOME=str(root),
                                     STORY_REGISTRIES='{"demo":"http://127.0.0.1:8760"}'))
        self.raw = {}
        self.entries = {}
        self.sent = []
        self.enterContext(patch.object(Registry, 'request', side_effect=self.remote))
        for name in ('narrative', 'human', 'life', 'shared', 'fantasy'):
            raw = (resource_catalog.ROOT / name / 'package.yaml').read_bytes()
            self.add(raw.replace(b'slug: herbalist', b'slug: workshop-story'))

    def add(self, raw):
        manifest = resource_catalog.parse_manifest(raw.decode())
        name, version = manifest['id'], manifest['version']
        owner = 'alice' if name == 'fantasy' else 'official'
        path = f'/packages/{owner}/{name}/versions/{version}'
        self.raw[path + '/manifest'] = raw
        requires = {k: dict(version=v, namespace='official',
                            sha256=self.entries[f'/packages/official/{k}/versions/{v}']['sha256'])
                    for k, v in manifest.get('requires', {}).items()}
        self.entries[path] = dict(id=name, namespace=owner, version=version, size=len(raw), sha256=digest(raw),
                                  digest=digest(serialize(manifest).encode()), requires=requires, license='MIT',
                                  rating='general', description='', installable=True, status='published')

    def remote(self, path, body=None, *, binary=False):
        if path == '/info':
            return {'site_id': 'local', 'protocol': 'workshop.release/1'}
        if path == '/submissions':
            self.sent.append(body)
            return {'status': 'published'}
        return self.raw[path] if binary else self.entries[path]

    def plan(self, roots=(ROOT,), action='install', expected=200):
        return self.call(BASE + '/plans', dict(profile_id='药铺', action=action, source='demo', roots=roots),
                         'admin', expected)

    def apply(self, plan, expected=200):
        return self.call(BASE + '/plans/' + plan['plan_id'] + '/apply', {}, 'admin', expected)

    def test_offline_profile_creation_and_uninstall(self):
        self.call(BASE + '/profiles', expected=403)
        p = self.plan()
        self.assertEqual(len(p['packages']), 5)
        result = self.apply(p)
        self.assertEqual(self.apply(p), result)
        self.assertEqual(self.call(BASE + '/operations/' + p['plan_id'], token='admin'), result)
        self.assertTrue(all(pkg['cached'] for pkg in self.plan()['packages']))
        selector = dict(profile_id='药铺', lock_id=result['lock_id'])
        query = '?' + urlencode(selector)
        os.environ['STORY_REGISTRIES'] = '{}'
        stories = self.call('/api/v1/stories' + query, token='admin')['items']
        self.assertEqual([s['id'] for s in stories], ['workshop-story'])
        path = '/api/v1/stories/workshop-story'
        self.call(path + '/form' + query, token='admin')
        self.call(path + '/casting' + query, token='admin')
        preview = self.call(path + '/casting/preview', selector, 'admin')
        create = dict(name='demo', story_id='workshop-story', seed=preview['seed'], **selector)
        self.call('/api/v1/saves/new', create, 'admin')
        self.apply(self.plan((), 'remove'))
        self.call('/api/v1/stories' + query, token='admin', expected=409)
        self.call('/api/v1/saves/demo/branches/main/context')

    def test_conflict_tamper_and_rollback(self):
        first, stale = self.plan(), self.plan()
        initial = self.apply(first)
        self.apply(stale, 409)
        self.add(b'id: life\nversion: 2.0.0\nresources: []\n')
        two = 'official/life@2.0.0'
        self.assertIn('life@1.0.0', self.plan((ROOT, two), expected=409)['detail'])
        plan = self.plan((two,))
        key = '/packages/official/life/versions/2.0.0/manifest'
        with patch.dict(self.raw, {key: b'bad'}):
            self.apply(plan, 409)
        self.assertEqual(self.call(BASE + '/profiles', token='admin')['items'][0]['lock_id'], initial['lock_id'])
        self.apply(plan)
        self.assertEqual(self.apply(self.plan((), 'rollback'))['lock_id'], initial['lock_id'])

    def test_withdrawn_dependency_not_reinstalled_from_cache(self):
        self.apply(self.plan())
        pending = self.plan()
        self.entries['/packages/official/life/versions/1.0.0']['installable'] = False
        self.apply(pending, 502)
        self.plan(expected=502)

    def test_previews_check_workspace_and_bindings(self):
        data = dict(source='demo', namespace='alice', id='fantasy', rating='general', license='MIT',
                    bindings=dict.fromkeys(('human', 'life', 'shared', 'narrative'), 'official'))
        local = {key.split('/')[3]: raw.decode() for key, raw in self.raw.items()}
        with patch.object(resource_library, 'source_snapshot', return_value=(local, 'v1')):
            p = self.call(BASE + '/publish/preview', data, 'admin')
            path = BASE + '/publish/' + p['plan_id'] + '/confirm'
            with patch.object(resource_library, 'source_snapshot', return_value=(local, 'v2')):
                self.call(path, {}, 'admin', 409)
            self.assertEqual(self.sent, [])
            self.call(path, {}, 'admin')
            self.call(path, {}, 'admin')
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]['raw'], local['fantasy'])
        self.assertEqual(self.sent[0]['requires']['human']['namespace'], 'official')
        self.assertNotIn('shared.anna', json.dumps(self.sent[0]['requires']))

    def test_bad_source_and_no_implicit_disk(self):
        os.environ['STORY_REGISTRIES'] = '{"demo":"http://private.invalid"}'
        self.call(BASE + '/profiles', token='admin', expected=400)
        with self.assertRaisesRegex(ValueError, 'narrative'):
            resource_catalog.load_closed({'shared': resource_catalog.parse_manifest(
                self.raw['/packages/official/shared/versions/1.0.0/manifest'].decode())})
