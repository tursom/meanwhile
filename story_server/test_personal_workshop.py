"""Exercise the two personal routers without a real deployment or a listener."""

import asyncio
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, HTTPException

from story_server import workshop, workshop_trust
import user_scope
from workshop import attest, local, swarm, transfer
from workshop.manager import Conflict, database, digest, profile_manifests, publication, serialize
from workshop.remote import Registry


class PersonalWorkshop(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.old = self.root / 'standalone'
        self.enterContext(patch.dict(os.environ, STORY_WORKSHOP_HOME=str(self.old),
                                      STORY_SWARM_PEERS='["127.0.0.1:9000"]',
                                      STORY_REGISTRIES='{"site":"https://example.invalid"}',
                                      STORY_REGISTRY_TOKEN_SITE='not-for-workshop'))
        self.revoked = False
        self.full = False
        self.published = 0
        self.enterContext(patch.object(user_scope.UserStorage, 'reserve', self.reserve))
        accounts = SimpleNamespace(root=self.root, deployment_id='deploy', guard=self.guard)

        def storage(name):
            principal = SimpleNamespace(deployment_id='deploy', user_id=name, user_epoch=1, auth_epoch=1,
                                        kind='manage' if name == 'a' else 'session')
            return user_scope.UserStorage(accounts, principal, frozenset({'workshop'}))

        self.a, self.b = storage('a'), storage('b')
        self.app = FastAPI()
        for module in (workshop, workshop_trust):
            self.app.include_router(module.router)
        self.manifest = dict(format='meanwhile.package/2', id='demo', package_id=str(uuid4()),
                             version='1.0.0', resources=[])
        self.raw = serialize(self.manifest)
        self.local = dict(profile_id='same', manifests=[self.raw], workspace=[])
        for target in ('workshop.swarm.fetch', 'workshop.transfer.fetch', 'workshop.imports.prefetch',
                       'workshop.imports.recheck', 'resource_catalog.load'):
            self.enterContext(patch(target, side_effect=AssertionError(target)))

    @contextmanager
    def guard(self, principal):
        if self.revoked:
            raise HTTPException(401)
        self.published += 1
        yield

    @contextmanager
    def reserve(self, size):
        self.assertGreater(size, 0)
        if self.full:
            raise HTTPException(507)
        yield

    def call(self, user, path, body=None, status=200):
        path, _, query = path.partition('?')
        request = dict(type='http', path='/workshop' + path, method='GET' if body is None else 'POST',
                       query_string=query.encode(), headers=[(b'content-type', b'application/json')])
        receive = AsyncMock(return_value={'type': 'http.request', 'body': json.dumps(body).encode()})
        send = AsyncMock()
        with user_scope.bind(user):
            asyncio.run(self.app(request, receive, send))
        start, response = [call.args[0] for call in send.await_args_list]
        self.assertEqual(start['status'], status, response)
        return json.loads(response['body'])

    def apply(self, user, plan, status=200):
        return self.call(user, f"/plans/{plan['plan_id']}/apply", {}, status)

    def load(self, user, key, name='same'):
        with user_scope.bind(user), profile_manifests(name, key) as manifests:
            return manifests

    def test_no_fallback_and_route_allowlist(self):
        self.call(None, '/profiles', status=403)
        self.call(replace(self.a, features=frozenset()), '/profiles', status=403)
        for kind in ('author', 'game'):
            with patch.object(self.a.principal, 'kind', kind):
                self.call(self.a, '/profiles', status=403)
        self.assertEqual(self.call(self.a, '/profiles'), {'items': [], 'sources': []})
        self.assertFalse(list((self.a.root / 'workshop').iterdir()))
        paths = {(next(iter(r.methods)), r.path) for m in (workshop, workshop_trust) for r in m.router.routes}
        self.assertEqual(paths, {(method, '/workshop/' + path) for method, suffixes in [
            ('GET', ['profiles', 'profiles/{profile_id}/transfer', 'operations/{plan_id}', 'trust']),
            ('POST', ['local/preview', 'plans', 'plans/{plan_id}/apply', 'trust', 'trust/history', 'transfer/preview'])
        ] for path in suffixes})
        for k, value in [('workspace', ['demo']), ('remote_roots', ['site:author/demo@1.0.0']),
                         ('shared_locks', [{}]), ('prefetch_id', str(uuid4())), ('owner_id', 'b')]:
            self.call(self.a, '/local/preview', {**self.local, k: value}, 422)
        self.call(self.a, '/transfer/preview', dict(profile_id='x', document={}, mirror='site'), 422)
        self.call(self.a, '/plans', dict(profile_id='x', action='install'), 422)
        with user_scope.bind(self.a):
            self.assertFalse(Registry.environment())
            self.assertFalse(Registry.sources())
            self.assertFalse(swarm.configured())
            with self.assertRaises(PermissionError):
                Registry('https://example.invalid').request('/info')
            with database() as manager, self.assertRaises(PermissionError):
                local.preview(manager, None, workspace=['demo'], profile_id='x', manifests=[], decisions={}, exclude=[])
        self.assertFalse(self.old.exists())

    def test_same_name_independent_locks_replay_and_removal(self):
        plan = self.call(self.a, '/local/preview', self.local)
        self.apply(self.b, plan, 404)
        result = self.apply(self.a, plan)
        key = result['lock_id']
        self.assertEqual(self.apply(self.a, plan), result)
        op = '/operations/' + plan['plan_id']
        self.assertEqual(self.call(self.a, op), result)
        self.call(self.b, op, status=404)
        with self.assertRaises(FileNotFoundError):
            self.load(self.b, key)
        other = dict(self.manifest, version='2.0.0')
        plan_b = self.call(self.b, '/local/preview', dict(self.local, manifests=[serialize(other)]))
        key_b = self.apply(self.b, plan_b)['lock_id']
        self.assertEqual(self.load(self.b, key_b)['demo']['version'], '2.0.0')
        with self.assertRaises(Conflict):
            self.load(self.b, key)
        self.assertEqual(self.load(self.a, key)['demo']['version'], '1.0.0')
        with user_scope.bind(self.a), database() as manager, user_scope.bind(self.b):
            with self.assertRaises(PermissionError):
                manager.manifests('same', key)
        self.assertFalse(self.call(self.b, '/profiles')['items'][0]['peer_enabled'])
        self.apply(self.b, self.call(self.b, '/plans', dict(profile_id='same', action='remove')))
        self.assertFalse(self.call(self.b, '/profiles')['items'])
        self.assertTrue(self.load(self.a, key))
        self.assertFalse(self.old.exists())

    def test_publication_revocation_capacity_and_old_plan(self):
        plan = self.call(self.a, '/local/preview', self.local)
        count = self.published
        self.full = True
        self.apply(self.a, plan, 507)
        self.full, self.revoked = False, True
        self.apply(self.a, plan, 401)
        self.revoked = False
        self.assertFalse(self.call(self.a, '/profiles')['items'])
        self.assertEqual(count, self.published)
        self.a.principal.user_epoch += 1
        self.apply(self.a, plan, 404)

    def portable(self):
        release = publication(self.manifest, self.raw, 'MIT', {})
        key = Ed25519PrivateKey.generate()
        proof = attest.issue(key, 'release', dict(subject=attest.subject(release)))
        package = dict(release, namespace='author', id='demo', digest=digest(self.raw.encode()),
                       kind='package', rating='general', attestations=[proof])
        doc = dict(format='meanwhile.transfer/1', roots=['demo'], packages=[package])
        return key, dict(profile_id='copy', document=doc)

    def test_cached_transfer_pin_and_revocation(self):
        key, body = self.portable()
        local_id = self.apply(self.a, self.call(self.a, '/local/preview', self.local))['lock_id']
        self.call(self.b, '/transfer/preview', body, 409)
        plan = self.call(self.a, '/transfer/preview', body)
        pin = dict(package_id=self.manifest['package_id'], issuer=attest.key_id(key), basis='checked', confirm=True)
        self.call(self.b, '/trust', pin, 409)
        self.call(self.a, '/trust', pin)
        self.assertFalse(self.call(self.b, '/trust')['items'])
        with self.assertRaises(Conflict):
            self.load(self.a, local_id)
        lock = self.apply(self.a, plan)['lock_id']
        self.assertTrue(self.load(self.a, lock, 'copy'))
        path = '/profiles/copy/transfer?lock_id=' + lock
        self.assertEqual(self.call(self.a, path), body['document'])
        self.call(self.b, path, status=404)
        proof = body['document']['packages'][0]['attestations'][0]
        history = attest.transition([], [key], 'revocation', {'target': attest.fingerprint(proof)})
        self.call(self.a, '/trust/history', dict(issuer=pin['issuer'], history=history, confirm=True))
        self.call(self.a, path, status=409)
        with self.assertRaises(Conflict):
            self.load(self.a, lock, 'copy')

    def test_eviction_and_corruption_never_fetch(self):
        lock = self.apply(self.a, self.call(self.a, '/local/preview', self.local))['lock_id']
        _, body = self.portable()
        plan = self.call(self.a, '/transfer/preview', body)
        with user_scope.bind(self.a), database() as manager:
            manager.db.execute("UPDATE blobs SET raw=x'00'")
        self.apply(self.a, plan, 409)
        with self.assertRaises(Conflict):
            self.load(self.a, lock)
        with user_scope.bind(self.a), database() as manager:
            manager.db.execute("UPDATE locks SET data='{}'")
        with self.assertRaises(Conflict):
            self.load(self.a, lock)

    def test_stored_remote_and_workspace_instructions_rejected_before_apply(self):
        plan = self.call(self.a, '/local/preview', self.local)
        with user_scope.bind(self.a), database() as manager:
            key = plan['plan_id']
            original = json.loads(manager.operation(key)['data'])
            for injected in (dict(action='install'), dict(remote_locks=[{}]), dict(workspace_revision='old'),
                             dict(lock=dict(original['lock'], remote_locks=[{}])), dict(mirror='site')):
                with self.subTest(injected=injected):
                    manager.db.execute('UPDATE plans SET data=? WHERE id=?', (serialize(original | injected), key))
                    self.apply(self.a, plan, 409)
            self.assertFalse(manager.profiles()['items'])

    def test_standalone_index_never_adopted(self):
        with user_scope.bind(None), database() as manager:
            plan = local.preview(manager, None, **self.local, decisions={}, exclude=[])
            lock = manager.apply(plan['plan_id'])['lock_id']
            self.assertTrue(manager.manifests('same', lock))
            self.assertTrue(manager.profiles()['sources'][0]['authenticated'])
        self.assertTrue((self.old / 'index.sqlite').is_file())
        self.assertEqual(self.call(self.a, '/profiles'), {'items': [], 'sources': []})
        with self.assertRaises(FileNotFoundError):
            self.load(self.a, lock)

    def test_linked_index_and_sidecars_refused(self):
        self.call(self.a, '/local/preview', self.local)
        real = self.a.root / 'workshop' / 'index.sqlite'
        for suffix in ('', '-journal', '-wal', '-shm'):
            link = self.b.root / 'workshop' / ('index.sqlite' + suffix)
            link.symlink_to(real)
            error = self.call(self.b, '/profiles', status=403)
            self.assertNotIn(str(self.root), str(error))
            link.unlink()
