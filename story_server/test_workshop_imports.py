"""Mixed import previews against disposable profiles and two in-memory registries."""

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from story_server.test_http import IsolatedHTTP
from story_server.test_local_workshop import BASE, package, spell
from story_server.test_workshop import StandaloneWorkshop
import resource_catalog
from workshop import local
from workshop.locks import digest, release_digest, resolve, serialize, share
from workshop.manager import Conflict, database
from workshop.remote import Registry, Release


class MixedImports(StandaloneWorkshop):
    def setUp(self):
        super().setUp()
        self.sites = {alias: f'https://{alias}.invalid' for alias in ('east', 'west')}
        self.enterContext(patch.dict(os.environ, STORY_REGISTRIES=json.dumps(self.sites),
                                     STORY_REGISTRY_TOKEN_EAST='private-token'))
        self.responses = {(url, '/info'): dict(site_id=alias, protocol='workshop.release/1')
                          for alias, url in self.sites.items()}
        self.requests = []
        self.enterContext(patch.object(Registry, 'request', autospec=True, side_effect=self.remote))
        self.magic = package('magic', dict(id='magic.Spell', resource_id=str(uuid4()), resource_version='1.0.0',
                             type='core.ResourceType', data={'fields': {'damage': {'type': 'integer'}}}))
        self.anna = package('anna', spell('anna', '1.0.0', 50, mode='singleton', accepts=['2.0.0']), magic=self.magic)
        self.bob = package('bob', spell('bob', '2.0.0', 80), magic=self.magic)
        self.magic_release = self.publish('east', self.magic)
        self.anna_release = self.publish('east', self.anna)

    def remote(self, registry, path, body=None, *, binary=False):
        self.assertIsNone(body)
        self.requests.append((registry.url, path))
        return self.responses[registry.url, path]

    def publish(self, alias, manifest):
        url = self.sites[alias]
        raw = serialize(manifest).encode()
        children = {k: self.responses[url, f'/packages/team/{k}/versions/{v}'] for k, v in manifest['requires'].items()}
        row = dict(format='meanwhile.release/2', id=manifest['id'], version=manifest['version'], namespace='team',
                   package_id=manifest['package_id'], provides=resource_catalog.provides(manifest),
                   requires={k: dict(namespace='team', version=p['version'], sha256=p['sha256']) for k, p in children.items()},
                   digest=digest(raw), sha256=digest(raw), size=len(raw), status='published', installable=True,
                   license='MIT', rating='general', description='')
        row['release_digest'] = release_digest(row, {k: p['release_digest'] for k, p in children.items()})
        path = Release.model_validate(row).path
        self.responses[url, path] = row
        self.responses[url, path + '/manifest'] = raw
        return row

    def preview(self, *roots, error=None, **fields):
        options = dict(profile_id='mixed', remote_roots=list(roots), manifests=[], decisions={}, exclude=[], workspace=[])
        return self.operation(lambda m: local.preview(m, None, **(options | fields)), error)

    def data(self, plan):
        self.assertTrue(plan['ready'], plan)
        with database() as manager:
            data = json.loads(manager.operation(plan['plan_id'])['data'])
        self.assertEqual(data['remote_locks'], data['lock']['remote_locks'])
        self.assertNotIn('private-token', serialize(data))
        return data

    def test_mixed_rebind_undo_apply_and_merge(self):
        root = 'east:team/anna@1.0.0'
        fields = dict(manifests=[serialize(self.bob)])
        plan = self.preview(root, **fields)
        conflict, = plan['conflicts']
        self.assertEqual(conflict['kind'], 'resource')
        self.assertIn(root, str(conflict['paths']))
        option, = [o for o in conflict['options'] if not o.get('disabled')]
        self.requests.clear()
        fields['prefetch_id'] = plan['prefetch_id']
        chosen = self.preview(root, **fields, decisions={conflict['id']: option['id']})
        self.assertTrue(chosen['ready'], chosen)
        self.assertFalse(self.preview(root, **fields)['ready'])
        self.preview('west:team/anna@1.0.0', **fields, error=Conflict)
        self.assertEqual(self.requests, [])
        locks = self.data(chosen)['remote_locks']
        self.assertEqual(locks, [resolve('east', ['team/anna@1.0.0'], {})])
        installed = self.apply(chosen)
        self.requests.clear()
        self.assertEqual(self.apply(chosen), installed)
        merged = self.preview(base_lock=installed['lock_id'])
        self.assertEqual(self.data(merged)['remote_locks'], locks)
        with database() as manager:
            self.assertEqual(manager.manifests('mixed', installed['lock_id'])['anna']['resources'][0]['data']['damage'], 80)
        self.assertFalse(self.requests)

    def test_colliding_versions_and_runtime_names(self):
        roots = ['east:team/magic@1.0.0', 'west:team/magic@2.0.0', 'west:team/magic@1.0.0']
        self.publish('west', dict(self.magic, version='2.0.0'))
        self.publish('west', package('magic'))
        plan = self.preview(*roots)
        self.assertFalse(plan['ready'])
        self.assertEqual(len(plan['roots']), 3)
        keep = next(r['key'] for r in plan['roots'] if r['origin'] == roots[2])
        chosen = self.preview(*roots, prefetch_id=plan['prefetch_id'], exclude=[r['key'] for r in plan['roots']
                                                                               if r['key'] != keep])
        lock, = self.data(chosen)['remote_locks']
        self.assertEqual(lock['source'], 'west')
        self.requests.clear()
        self.apply(chosen)
        self.assertEqual({url for url, _ in self.requests}, {self.sites['west']})

    def test_identical_parent_bytes_keep_distinct_dependency_pins(self):
        alternate = self.publish('west', dict(self.magic, name='另一原文'))
        west = self.publish('west', self.anna)
        self.assertEqual(west['sha256'], self.anna_release['sha256'])
        roots = ['east:team/anna@1.0.0', 'west:team/anna@1.0.0']
        plan = self.preview(*roots)
        self.assertEqual(len({r['key'] for r in plan['roots']}), 2)
        self.assertFalse(plan['ready'])
        chosen = self.preview(*roots, prefetch_id=plan['prefetch_id'], exclude=[plan['roots'][0]['key']])
        data = self.data(chosen)
        self.assertEqual([lock['source'] for lock in data['remote_locks']], ['west'])
        self.assertEqual(data['lock']['packages'][0]['requires']['magic']['sha256'], alternate['sha256'])
        installed = self.apply(chosen)
        merged = self.preview(roots[0], base_lock=installed['lock_id'])
        self.assertFalse(merged['ready'])
        self.assertEqual(len(merged['roots']), 2)

    def test_exact_provider_cannot_be_rebound_to_a_local_file(self):
        root = 'east:team/anna@1.0.0'
        local = serialize(dict(self.magic, name='本地修订'))
        plan = self.preview(root, manifests=[local])
        row, = plan['conflicts']
        self.assertIn(root, str(row['paths']))
        for choice in row['options']:
            chosen = self.preview(root, manifests=[local], decisions={row['id']: choice['id']})
            data = self.data(chosen)
            if choice['id'] == digest(local.encode()):
                self.assertEqual(data['remote_locks'], [])
                self.assertEqual(data['lock']['roots'], ['magic'])
            else:
                self.assertEqual(data['lock']['roots'], ['anna'])
                self.assertNotIn(digest(local.encode()), data['sources'])

    def test_local_consumer_can_explicitly_select_an_indirect_provider(self):
        self.publish('west', dict(self.magic, name='另一原文'))
        self.publish('west', package('other', magic=self.magic))
        roots = ['east:team/anna@1.0.0', 'west:team/other@1.0.0']
        fields = dict(manifests=[serialize(package('user', magic=self.magic))])
        plan = self.preview(*roots, **fields)
        self.assertFalse(plan['ready'])
        self.assertEqual({c['kind'] for c in plan['conflicts']}, {'dependency', 'package'})
        sha = self.magic_release['sha256']
        row = next(c for c in plan['conflicts'] if c['kind'] == 'dependency')
        decisions = {row['id']: sha}
        bound = self.preview(*roots, **fields, decisions=decisions)
        conflict = next(c for c in bound['conflicts'] if c['kind'] == 'package')
        decisions[conflict['id']] = sha
        chosen = self.preview(*roots, **fields, decisions=decisions)
        self.assertEqual(self.data(chosen)['lock']['roots'], ['anna', 'user'])
        # Binding to a provider changes which roots the package decision disables.
        decisions[row['id']] = next(o['id'] for o in row['options'] if o['id'] != sha)
        self.assertFalse(self.preview(*roots, **fields, decisions=decisions)['ready'])

    def test_shared_lock_and_partial_source_retention(self):
        self.publish('west', self.magic)
        self.publish('east', package('extra'))
        lock = resolve('east', ['team/anna@1.0.0', 'team/extra@1.0.0'], {'magic': 'west'})
        doc = share(lock).model_dump()
        fake = deepcopy(doc)
        fake['packages'][0]['sha256'] = 'a' * 64
        self.preview(shared_locks=[fake], error=Conflict)
        self.preview(shared_locks=[dict(doc, url='https://unknown.invalid')], error=ValueError)
        fields = dict(shared_locks=[doc], manifests=[serialize(package('user', magic=self.magic))])
        first = self.preview(**fields)
        self.assertEqual(self.data(first)['remote_locks'], [lock])
        excluded = [r['key'] for r in first['roots'] if r['origin'].startswith('east:')]
        plan = self.preview(**fields, prefetch_id=first['prefetch_id'], exclude=excluded)
        part, = self.data(plan)['remote_locks']
        self.assertEqual([(p['source'], p['id']) for p in part['packages']], [('west', 'magic')])
        self.apply(plan)

    def test_tampering_identity_signatures_and_raw_bytes(self):
        root = 'east:team/anna@1.0.0'
        path = Release.model_validate(self.magic_release).path + '/manifest'
        change = {(self.sites['east'], path): b'bad'}
        with patch.dict(self.responses, change):
            self.preview(root, error=Conflict)
        plan = self.preview(root)
        with patch.dict(self.responses, change):
            self.apply(plan, Conflict)
        with patch.dict(self.responses[self.sites['east'], '/info'], site_id='changed'):
            self.apply(plan, Conflict)
        with patch.dict(self.magic_release, description='changed'):
            self.apply(plan, Conflict)
        with patch.dict(self.anna_release, attestations=[{'proof': 'fixture'}]):
            self.preview(root, error=ValueError)
        from workshop import attest
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        proof = attest.issue(Ed25519PrivateKey.generate(), 'release', {'subject': attest.subject(self.anna_release)})
        with patch.dict(self.anna_release, attestations=[proof]):
            signed = self.preview(root)
            self.assertIn('untrusted', [p['security']['status'] for p in signed['packages']])
            entry = self.data(signed)['remote_locks'][0]['packages'][0]
            self.assertEqual(entry['attestations'], self.anna_release['attestations'])
        self.apply(signed, Conflict)
        with database() as manager:
            self.assertFalse(manager.profiles()['items'])
            self.assertIsNone(manager.blob(self.magic_release['sha256']))

    def test_reject_unknown_alias_and_wrong_dependency_identity(self):
        for root in ('unknown:team/anna@1.0.0', 'team/anna@1.0.0', 'https://invalid/team/anna@1.0.0'):
            self.preview(root, error=ValueError)
        self.assertFalse(self.requests)
        self.publish('east', dict(self.anna, dependency_ids={'magic': str(uuid4())}))
        self.preview('east:team/anna@1.0.0', error=Conflict)


class PersonalImports(IsolatedHTTP):
    features = frozenset({'workshop'})

    def start(self):
        if os.getenv('WORKSHOP_IMPORT_DIST'):
            self.enterContext(patch('story_server.main.DIST', Path(os.environ['WORKSHOP_IMPORT_DIST']).resolve()))
        super().start()

    def test_no_remote_imports_or_operator_credentials(self):
        with patch.object(Registry, 'request', side_effect=AssertionError('unexpected remote request')):
            for fields in ({'remote_roots': ['east:team/anna@1.0.0']}, {'shared_locks': [{}]},
                           {'prefetch_id': str(uuid4())}):
                body = dict(profile_id='mixed', manifests=[serialize(package('extra'))], **fields)
                self.call(BASE + '/local/preview', body, 'game', 403)
                self.call(BASE + '/local/preview', body, 'admin', 422)
            self.assertFalse(self.call(BASE + '/profiles', token='admin')['items'])

    @skipUnless(os.getenv('WORKSHOP_IMPORT_DIST'), 'requires a Vite build and Playwright')
    def test_browser(self):
        # Use the actual single-mode login and the personal UI, without injecting a bearer header.
        script = r"""
        const assert = require('node:assert/strict');
        const { chromium } = require('playwright-core');
        (async () => {
          const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
          try {
            const page = await browser.newPage();
            page.setDefaultTimeout(6000);
            const button = name => page.getByRole('button', { name, exact: true });
            const errors = [];
            page.on('pageerror', e => errors.push(e.message));
            await page.route('**/*', route => new URL(route.request().url()).origin === process.argv[1]
                ? route.continue() : route.abort());
            await page.goto(process.argv[1]);
            await button('创意工坊').click();
            for (const name of ['上游管理', '新建组合', '发布本地包']) assert(await button(name).isDisabled());
            await button('离线组合').click();
            assert.equal(await page.getByLabel(/远程根包/).count(), 0);
            await page.getByLabel('离线组合 ID').fill('mixed');
            await page.getByLabel('粘贴整包 YAML 1').fill(process.argv[2]);
            await button('预览离线组合').click();
            await page.getByText('已就绪', {exact: true}).waitFor();
            for (const width of [1280, 320]) {
              await page.setViewportSize({width, height: 844});
              const overflow = await page.locator('html, .workshop, .local-workshop').evaluateAll(
                els => els.filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.className));
              assert.deepEqual(overflow, []);
            }
            await button('确认安装').click();
            await page.getByText('组合 · mixed', {exact: true}).waitFor();
            assert.deepEqual(errors, []);
          } finally { await browser.close(); }
        })().catch(error => { console.error(error); process.exitCode = 1; });
        """
        frontend = Path(__file__).resolve().parents[1] / 'admin/frontend'
        subprocess.run(['node', '-e', script, self.url, serialize(package('extra'))], cwd=frontend,
                       check=True, timeout=45)
        with database() as manager:
            lock = manager.lock(manager.profile('mixed')['current_id'])
            self.assertEqual(lock['roots'], ['extra'])
            self.assertFalse(lock.get('remote_locks'))
