"""End-to-end local Workshop API tests; the registry transport is a disposable fixture."""

from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote, urlencode
from uuid import uuid4

from story_server.test_http import IsolatedHTTP
import resource_catalog
import resource_library
from workshop.manager import database, digest, serialize
from workshop.locks import release_digest
from workshop.remote import Registry


BASE = '/api/v1/workshop'
ROOT = 'alice/fantasy@1.0.0'
DEMO = 'http://127.0.0.1:8760'
MIRROR = 'https://mirror.example.org/site'
FANTASY = '/packages/alice/fantasy/versions/1.0.0'
LIFE = '/packages/official/life/versions/1.0.0'
PROFILE = BASE + '/profiles/' + quote('药铺')


class WorkshopFixture(IsolatedHTTP):
    def setUp(self):
        super().setUp()
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, STORY_WORKSHOP_HOME=str(root),
                                     STORY_REGISTRIES=json.dumps(dict(demo=DEMO, mirror=MIRROR)),
                                     STORY_REGISTRY_TOKEN_DEMO='demo-secret', STORY_REGISTRY_TOKEN_MIRROR='other-secret'))
        self.raw = {}
        self.entries = {}
        self.sent = []
        self.requests = []
        self.sites = {DEMO: 'local', MIRROR: 'mirror'}
        self.mirror = {}
        self.enterContext(patch.object(Registry, 'request', autospec=True, side_effect=self.remote))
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
        self.entries[path] = dict(format='meanwhile.release/2', package_id=manifest['package_id'],
                                  provides=resource_catalog.provides(manifest), id=name, namespace=owner,
                                  version=version, size=len(raw), sha256=digest(raw),
                                  digest=digest(serialize(manifest).encode()), requires=requires, license='MIT',
                                  rating='general', description='', installable=True, status='published')
        children = {k: self.entries[f'/packages/official/{k}/versions/{v}']['release_digest']
                    for k, v in manifest.get('requires', {}).items()}
        self.entries[path]['release_digest'] = release_digest(self.entries[path], children)

    def add_empty(self, name, version, package_id):
        self.add(serialize(dict(format='meanwhile.package/2', id=name, package_id=package_id,
                                version=version, resources=[])).encode())

    def remote(self, remote, path, body=None, *, binary=False):
        self.requests.append((remote.url, remote.token, path))
        if path == '/info':
            return {'site_id': self.sites[remote.url], 'protocol': 'workshop.release/1'}
        if path == '/submissions':
            self.sent.append(body)
            return {'status': 'published'}
        if remote.url == MIRROR and path in self.mirror:
            return self.mirror[path]
        return self.raw[path] if binary else self.entries[path]

    def plan(self, roots=(ROOT,), action='install', expected=200, profile='药铺', **fields):
        data = dict(profile_id=profile, action=action, source='demo', roots=roots, **fields)
        return self.call(BASE + '/plans', data, 'admin', expected)

    def apply(self, plan, expected=200):
        return self.call(BASE + '/plans/' + plan['plan_id'] + '/apply', {}, 'admin', expected)

    def bundle(self, lock_id, expected=200, id='selection'):
        data = dict(source='demo', profile_id='药铺', lock_id=lock_id, namespace='bob', id=id,
                    version='1.2.3', license='MIT', rating='general', description='精选')
        return self.call(BASE + '/bundles/preview', data, 'admin', expected)


class WorkshopHTTP(WorkshopFixture):
    def test_source_management_and_credentials(self):
        path = BASE + '/sources/public'
        os.environ['STORY_REGISTRY_TOKEN_PUBLIC'] = 'never-borrow-this'
        self.call(path, {'url': DEMO}, expected=403, method='PUT')
        self.call(path + '/check', expected=403)
        for url in ('http://example.org', 'https://user:pass@example.org', 'https://example.org?secret',
                    'https://example.org/#bad', 'https://example.org/v1/'):
            self.call(path, {'url': url}, 'admin', 400, method='PUT')
        self.call(path, {'url': DEMO, 'token': 'bad'}, 'admin', 422, method='PUT')
        self.call(BASE + '/sources/demo', {'url': MIRROR, 'expected_url': DEMO}, 'admin', 409, method='PUT')
        self.call(BASE + '/sources/demo', {'expected_url': DEMO}, 'admin', 409, method='DELETE')
        result = self.call(path, {'url': DEMO + '/'}, 'admin', method='PUT')
        self.assertEqual(result, self.call(BASE + '/profiles', token='admin'))
        self.assertNotIn('demo-secret', json.dumps(result))
        self.assertEqual(result['sources'][-1], dict(name='public', url=DEMO, managed=True, authenticated=False))
        self.assertEqual(self.requests, [])
        self.assertEqual(self.call(path + '/check', token='admin'), dict(site_id='local', url=DEMO))
        self.assertEqual(self.requests, [(DEMO, '', '/info')])
        self.call(path, {'url': MIRROR}, 'admin', 409, method='PUT')
        self.call(path, {'url': MIRROR, 'expected_url': DEMO}, 'admin', method='PUT')
        self.call(path, {'expected_url': DEMO}, 'admin', 409, method='DELETE')
        with patch.dict(os.environ, STORY_REGISTRIES=json.dumps({'public': DEMO})):
            self.call(path + '/check', token='admin')
            self.assertEqual(self.requests[-1], (DEMO, 'never-borrow-this', '/info'))
        self.call(path + '/check', token='admin')
        self.assertEqual(self.requests[-1], (MIRROR, '', '/info'))
        self.call(path, {'expected_url': MIRROR}, 'admin', method='DELETE')
        self.call(path + '/check', token='admin', expected=400)

    def test_source_removal_preserves_cross_source_locks(self):
        path = BASE + '/sources/public'
        self.call(path, {'url': MIRROR}, 'admin', method='PUT')
        plan = self.plan(overrides={'life': 'public'})
        installed = self.apply(plan)
        result = self.call(path, {'expected_url': MIRROR}, 'admin', method='DELETE')
        self.assertEqual(result['items'][0]['registries'], plan['registries'])
        self.assertEqual(result['items'][0]['lock_id'], installed['lock_id'])
        self.requests.clear()
        self.plan(overrides={'life': 'public'}, expected=400)
        self.assertEqual(self.requests, [])
        self.call(path, {'url': MIRROR}, 'admin', method='PUT')
        self.plan(overrides={'life': 'public'})

    def test_cross_source_resolution_only_uses_local_aliases(self):
        self.entries[FANTASY]['requires']['human'].update(source='demo', url='https://invalid.example')
        roots = ['mirror:' + ROOT]
        overrides = {'life': 'demo'}
        self.plan(['unknown:' + ROOT], expected=400)
        self.plan(roots, expected=400, overrides={'life': 'unknown'})
        self.assertEqual(self.requests, [])
        plan = self.plan(roots, overrides=overrides)
        sources = {p['id']: p['source'] for p in plan['packages']}
        self.assertEqual(sources, dict(fantasy='mirror', narrative='mirror', human='mirror', shared='mirror', life='demo'))
        result = self.apply(plan)
        for url, token, path in self.requests:
            if path != '/info':
                target = (DEMO, 'demo-secret') if path.startswith(LIFE) else (MIRROR, 'other-secret')
                self.assertEqual((url, token), target)
        profile = self.call(BASE + '/profiles', token='admin')['items'][0]
        self.assertEqual(profile['overrides'], overrides)
        self.bundle(result['lock_id'], 409)
        mirrored = self.plan([ROOT, 'mirror:official/life@1.0.0'])
        self.assertEqual(len(mirrored['packages']), 5)
        self.mirror[LIFE] = dict(self.entries[LIFE], license='changed')
        self.apply(mirrored, 409)
        self.plan([ROOT, 'mirror:official/life@1.0.0'], expected=409)
        self.mirror.clear()
        self.apply(mirrored)

    def test_mirror_must_match_binding_and_stay_pinned(self):
        for change, status in [({'sha256': '0' * 64}, 409), ({'namespace': 'bob'}, 502), ({'version': '1.1.0'}, 502)]:
            with self.subTest(change=change):
                self.mirror[LIFE] = dict(self.entries[LIFE], **change)
                self.plan(overrides={'life': 'mirror'}, expected=status)
        self.mirror.clear()
        pending = self.plan(overrides={'life': 'mirror'})
        self.sites[MIRROR] = 'different'
        self.apply(pending, 409)
        self.sites[MIRROR] = 'mirror'
        self.mirror[LIFE + '/manifest'] = b'bad'
        self.apply(pending, 409)
        self.assertEqual(self.call(BASE + '/profiles', token='admin')['items'], [])

    def test_release_requires_v2_identity_and_valid_provisions(self):
        release = self.entries[FANTASY]
        item = release['provides'][0]
        invalid = [dict(format='workshop.release/1'), dict(package_id='A' * 8 + release['package_id'][8:]),
                   dict(provides=[item, item]), dict(provides=[item, dict(item, id='fantasy.Other')])]
        for field, value in [('id', 'other.Map'), ('resource_id', 'invalid'), ('resource_version', '01.0.0'),
                             ('coexistence', 'unknown'), ('definition_digest', 'bad')]:
            invalid.append(dict(provides=[dict(item, **{field: value})]))
        for changes in invalid:
            with self.subTest(changes=changes), patch.dict(release, changes):
                self.plan(expected=502)
        for key in ('format', 'package_id', 'provides'):
            with self.subTest(missing=key), patch.dict(release):
                del release[key]
                self.plan(expected=502)
                self.entries['/packages?q='] = dict(items=[release])
                self.call(BASE + '/search?source=demo', token='admin', expected=502)

    def test_identity_conflicts_across_names_and_sources(self):
        uid = self.entries[LIFE]['package_id']
        for version in ('1.0.0', '2.0.0'):
            self.add_empty('extra', version, uid)
            root = 'mirror:official/extra@' + version
            detail = self.plan([ROOT, root], expected=409)['detail']
            self.assertIn('life@1.0.0', detail)
            self.assertIn(root, detail)
        self.apply(self.plan())
        for field in ('sha256', 'digest', 'release_digest'):
            with self.subTest(field=field), patch.dict(self.entries[FANTASY], {field: '0' * 64}):
                self.plan(expected=409)

    def test_install_checks_identity_against_manifest_even_when_cached(self):
        self.apply(self.plan())
        release = self.entries[FANTASY]
        for changes in (dict(package_id=str(uuid4())), dict(provides=[])):
            with self.subTest(changes=changes), patch.dict(release, changes):
                self.plan(profile='other', expected=409)
                children = {k: self.entries[f'/packages/official/{k}/versions/{v["version"]}']['release_digest']
                            for k, v in release['requires'].items()}
                release['release_digest'] = release_digest(release, children)
                self.apply(self.plan(profile='other'), 409)
        self.assertEqual(len(self.call(BASE + '/profiles', token='admin')['items']), 1)

    def test_share_and_verify_closed_graph(self):
        self.entries[FANTASY]['description'] = 'private text'
        initial = self.apply(self.plan(overrides={'life': 'mirror'}))
        path = PROFILE + '/export?lock_id=' + initial['lock_id']
        doc = self.call(path, token='admin')
        self.assertEqual(doc['format'], 'meanwhile.lock/2')
        for pin in doc['packages']:
            release = self.entries[f"/packages/{pin['namespace']}/{pin['id']}/versions/{pin['version']}"]
            for field in ('format', 'package_id', 'provides'):
                self.assertEqual(pin[field], release[field])
        for word in ('secret', 'http', 'private text', 'resources', 'raw', os.environ['STORY_WORKSHOP_HOME']):
            self.assertNotIn(word, serialize(doc))

        def preview(document, expected=200):
            return self.call(BASE + '/import/preview', dict(profile_id='copy', document=document), 'admin', expected)

        self.requests.clear()
        with patch.dict(os.environ, STORY_REGISTRIES=json.dumps(dict(demo=DEMO))):
            self.assertEqual(self.call(path, token='admin'), doc)
            preview(doc, 400)
        preview(dict(doc, url='https://untrusted.invalid'), 400)
        legacy = preview(dict(doc, format='workshop.lock/1'), 400)
        self.assertIn('旧版', legacy['detail'])
        self.assertEqual(self.requests, [])
        self.sites[MIRROR] = 'changed'
        preview(doc, 409)
        self.sites[MIRROR] = 'mirror'
        preview(dict(doc, packages=doc['packages'][:-1]), 409)
        tampered = deepcopy(doc)
        tampered['packages'][0]['requires']['life']['namespace'] = 'bob'
        preview(tampered, 409)
        tampered = deepcopy(doc)
        tampered['packages'][0]['sha256'] = '0' * 64
        preview(tampered, 409)
        tampered = deepcopy(doc)
        tampered['packages'][0]['package_id'] = str(uuid4())
        preview(tampered, 409)
        tampered = deepcopy(doc)
        tampered['packages'][0]['provides'][0]['definition_digest'] = '0' * 64
        preview(tampered, 409)
        plan = preview(doc)
        self.assertEqual(plan['action'], 'install')
        self.assertEqual(len(self.call(BASE + '/profiles', token='admin')['items']), 1)
        self.assertEqual(self.apply(plan)['lock_id'], initial['lock_id'])

    def test_updates_only_suggest_complete_roots_and_search_kind(self):
        self.add_empty('extra', '1.0.0', str(uuid4()))
        other = 'official/extra@1.0.0'
        current, latest = 'mirror:' + ROOT, 'mirror:alice/fantasy@1.10.0'
        initial = self.apply(self.plan([current, other]))
        release = self.entries[FANTASY]
        bundle = dict(release, version='1.10.0', kind='bundle')
        page = dict(items=[dict(release, version='1.9.99'), bundle, dict(release, version='2.0.0', status='withdrawn'),
                           dict(release, namespace='bob', version='3.0.0')], next_cursor='100')
        self.mirror['/packages?namespace=alice&id=fantasy&sort=version'] = page
        self.entries['/packages?namespace=official&id=extra&sort=version'] = dict(items=[])
        self.entries['/packages?q='] = page
        search = self.call(BASE + '/search?source=demo', token='admin')
        self.assertEqual([p['kind'] for p in search['items']], ['package', 'bundle', 'package'])
        self.assertEqual(search['items'][0]['package_id'], release['package_id'])
        self.assertEqual(search['items'][0]['provides'], release['provides'])
        result = self.call(PROFILE + '/updates?lock_id=' + initial['lock_id'], token='admin')
        self.assertEqual(result, dict(items=[dict(current=current, latest=latest)], roots=[latest, other]))
        self.assertEqual(self.call(BASE + '/profiles', token='admin')['items'][0]['lock_id'], initial['lock_id'])

    def test_bundle_publishes_only_the_generated_root_manifest(self):
        initial = self.apply(self.plan(['demo:' + ROOT, 'official/life@1.0.0']))
        self.bundle(initial['lock_id'], 409, id='human')
        with patch.object(resource_library, 'source_snapshot', side_effect=AssertionError('unexpected local read')):
            plan = self.bundle(initial['lock_id'])
            self.assertEqual(self.sent, [])
            manifest = resource_catalog.parse_manifest(plan['raw'])
            self.assertNotIn(manifest['package_id'], {p['package_id'] for p in self.entries.values()})
            self.assertEqual(manifest, dict(
                format='meanwhile.package/2', package_id=manifest['package_id'],
                id='selection', version='1.2.3', requires=dict(fantasy='1.0.0', life='1.0.0'), resources=[],
                dependency_ids={self.entries[p]['id']: self.entries[p]['package_id'] for p in (FANTASY, LIFE)}))
            path = BASE + '/publish/' + plan['plan_id'] + '/confirm'
            self.call(path, {}, 'admin')
            self.call(path, {}, 'admin')
        self.assertEqual(len(self.sent), 1)
        body = self.sent[0]
        self.assertEqual(body['kind'], 'bundle')
        self.assertEqual(body['raw'], plan['raw'])
        self.assertEqual(body['requires'], {self.entries[p]['id']: {k: self.entries[p][k]
                                           for k in ('namespace', 'sha256', 'version')} for p in (FANTASY, LIFE)})
        self.assertNotIn('shared.anna', serialize(body))
        pending = self.bundle(initial['lock_id'])
        self.assertEqual(pending['raw'], plan['raw'])
        self.apply(self.plan())
        self.call(BASE + '/publish/' + pending['plan_id'] + '/confirm', {}, 'admin', 409)
        self.assertEqual(len(self.sent), 1)

    def test_bundle_uses_current_lock_after_remote_checks(self):
        initial = self.apply(self.plan())
        preview = self.bundle(initial['lock_id'])
        remove = self.plan((), 'remove')
        release = Registry.release

        def switch_during_check(remote, coordinate):
            if coordinate == ROOT:
                with database() as manager:
                    manager.apply(remove['plan_id'])
            return release(remote, coordinate)

        with patch.object(Registry, 'release', switch_during_check):
            self.call(BASE + '/publish/' + preview['plan_id'] + '/confirm', {}, 'admin', 409)
        self.assertEqual(self.sent, [])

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
        self.add_empty('life', '2.0.0', self.entries[LIFE]['package_id'])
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

    def test_old_locks_are_not_silently_upgraded(self):
        first = self.apply(self.plan())
        self.requests.clear()
        with database() as manager:
            lock = manager.lock(first['lock_id'])
            self.assertEqual(lock['format'], 3)
            for package in lock['packages']:
                del package['format'], package['package_id'], package['provides']
            for version in (2, 1):
                if version == 1:
                    lock['registry'] = lock.pop('registries')['demo']
                    for package in lock['packages']:
                        del package['source'], package['kind']
                legacy = serialize(dict(lock, format=version))
                old_id = digest(legacy.encode())
                manager.db.execute('INSERT INTO locks VALUES (?,?)', (old_id, legacy))
                manager.db.execute('UPDATE profiles SET current_id=?', (old_id,))
                error = self.call(PROFILE + '/export?lock_id=' + old_id, token='admin', expected=409)
                self.assertIn('旧版', error['detail'])
                self.plan(expected=409)
        self.assertEqual(self.requests, [])

    def test_prune_keeps_previous_and_other_profiles(self):
        def counts():
            with database() as manager:
                return tuple(manager.db.execute('SELECT (SELECT count(*) FROM locks), count(*) FROM blobs').fetchone())

        self.apply(self.plan())
        self.apply(self.plan(['official/life@1.0.0'], profile='other'))
        versions = []
        for version in ('2.0.0', '3.0.0'):
            self.add_empty('life', version, self.entries[LIFE]['package_id'])
            versions.append(self.apply(self.plan(['official/life@' + version]))['lock_id'])
        self.assertEqual(counts(), (3, 3))
        self.requests.clear()
        self.assertEqual(self.apply(self.plan((), 'rollback'))['lock_id'], versions[0])
        self.apply(self.plan((), 'remove'))
        self.assertEqual(counts(), (1, 1))
        self.apply(self.plan((), 'remove', profile='other'))
        self.assertEqual(counts(), (0, 0))
        self.assertEqual(self.requests, [])

    def test_previews_check_workspace_and_bindings(self):
        data = dict(source='demo', namespace='alice', id='fantasy', rating='general', license='MIT',
                    bindings=dict.fromkeys(('human', 'life', 'shared', 'narrative'), 'official'))
        local = {key.split('/')[3]: raw.decode() for key, raw in self.raw.items()}
        with patch.object(resource_library, 'source_snapshot', return_value=(local, 'v1')):
            with patch.dict(self.entries[LIFE], package_id=str(uuid4())):
                self.call(BASE + '/publish/preview', data, 'admin', 409)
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
