"""An account, a reviewer and an issuer need not be controlled by the same key."""

from copy import deepcopy
import json
import os
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from story_server import test_workshop as fixture
from workshop import attest
from workshop.manager import database
from workshop.seed import Seed, snapshot
from workshop.attest import key_id, issue, subject, transition, fingerprint


BASE, LIFE = fixture.BASE, fixture.LIFE
ROOT = 'official/life@1.0.0'
new_key = Ed25519PrivateKey.generate


def sign(doc, key, issuer=None, **times):
    return issue(key, 'release', dict(subject=subject(doc)), issuer=issuer, **times)


class StatementTest(unittest.TestCase):
    def setUp(self):
        self.key = new_key()
        self.doc = dict(package_id=str(uuid4()), version='1.0.0', release_digest='f' * 64)

    def test_signature_covers_role_subject_and_canonical_encoding(self):
        proof = sign(self.doc, self.key)
        self.assertEqual(attest.validate([proof], self.doc), [proof['statement']])
        for field, value in [('issuer', key_id(new_key())), ('type', 'authorship'), ('issued_at', 0)]:
            with patch.dict(proof['statement'], {field: value}), self.assertRaises(ValueError):
                attest.verify(proof)
        with self.assertRaises(ValueError):
            attest.validate([proof], dict(self.doc, release_digest='e' * 64))
        with self.assertRaises(ValueError):
            attest.verify(dict(proof, signature=proof['signature'] + '=='))
        with self.assertRaises(ValueError):
            attest.verify(dict(proof, extra=True))

    def test_threshold_and_rotation(self):
        a, b, c, other = [new_key() for _ in range(4)]
        policy = transition([], [self.key], 'recovery_policy', dict(keys=[key_id(a), key_id(b)], threshold=2))
        for keys in ([a, c], [a, other, c], [a, a, c]):
            with self.assertRaises(ValueError):
                transition(policy, keys, 'recovery', {'new_key': key_id(c)})
        recovered = transition(policy, [a, b, c], 'recovery', {'new_key': key_id(c)})
        rotated = transition(recovered, [c, other], 'rotation', {'new_key': key_id(other)})
        with self.assertRaises(ValueError):
            transition(rotated, [other, c], 'rotation', {'new_key': key_id(c)})
        with self.assertRaises(ValueError):
            transition(rotated, [a, b, new_key()], 'recovery', {'new_key': key_id(c)})
        with self.assertRaises(ValueError):
            attest.authority(key_id(self.key), rotated[1:])
        rotated[-1]['cosignatures'] = recovered[-1]['cosignatures'][-1:]
        with self.assertRaises(ValueError):
            attest.authority(key_id(self.key), rotated)


class TrustHTTP(fixture.WorkshopFixture):
    def setUp(self):
        super().setUp()
        self.key = new_key()
        self.issuer = key_id(self.key)
        self.doc = self.entries[LIFE]
        self.doc['attestations'] = [sign(self.doc, self.key)]
        self.pin = dict(package_id=self.doc['package_id'], issuer=self.issuer, basis='外部核对', confirm=True)

    def test_manual_pin_then_block_impersonation_and_unsigned_updates(self):
        self.call(BASE + '/trust', self.pin, 'admin', 409)
        plan = self.plan([ROOT])
        self.assertEqual(plan['packages'][0]['security']['status'], 'untrusted')
        self.assertFalse(self.call(BASE + '/trust', token='admin')['items'])
        self.call(BASE + '/trust', self.pin, 'admin')
        self.call(BASE + '/trust', self.pin, 'admin', 409)
        self.apply(plan)
        uid = self.doc['package_id']
        self.add_empty('life', '2.0.0', uid)
        newer = self.entries[LIFE.replace('1.0.0', '2.0.0')]
        for bad in ([], [sign(newer, new_key())], [sign(newer, new_key(), self.issuer)],
                    [sign(newer, self.key, issued_at=1, expires_at=2)]):
            newer['attestations'] = bad
            blocked = self.plan(['official/life@2.0.0'])
            self.assertEqual(blocked['packages'][0]['security']['status'], 'blocked')
            self.apply(blocked, 409)
        other = new_key()
        history = transition([], [self.key, other], 'rotation', {'new_key': key_id(other)})
        newer['attestations'] = [*history, sign(newer, other, self.issuer)]
        self.apply(self.plan(['official/life@2.0.0']))
        self.apply(self.plan([ROOT]), 409)
        fork = transition([], [self.key], 'revocation', {'target': 'a' * 64})
        self.call(BASE + '/trust/history', dict(issuer=self.issuer, history=fork, confirm=True), 'admin', 409)
        self.assertEqual(len(self.call(BASE + '/profiles', token='admin')['items']), 1)

    def test_delegation_scoped_revocation_after_preview_and_local_downgrade(self):
        work = new_key()
        history = transition([], [self.key], 'delegation', dict(delegate=key_id(work),
                             package_id=self.doc['package_id'], until=int(time.time()) + 3600))
        self.doc['attestations'] = [*history, sign(self.doc, work, self.issuer)]
        plan = self.plan([ROOT])
        self.call(BASE + '/trust', self.pin, 'admin')
        history = transition(history, [self.key], 'revocation', {'target': fingerprint(history[0])})
        self.call(BASE + '/trust/history', dict(issuer=self.issuer, history=history, confirm=True), 'admin')
        self.apply(plan, 409)
        local = dict(format='meanwhile.package/2', package_id=self.doc['package_id'], version='2.0.0',
                     id='life', resources=[])
        offline = self.call(BASE + '/local/preview', dict(profile_id='本机', manifests=[json.dumps(local)]), 'admin')
        self.apply(offline, 409)

    def test_review_cannot_act_as_author(self):
        review = issue(self.key, 'content_review', dict(subject=subject(self.doc),
                       policy=dict(id='public', jurisdiction='CN', version='1'), result='approved'))
        revoke = issue(self.key, 'revocation', dict(target=fingerprint(review)))
        self.doc['attestations'] = [review, revoke]
        info = self.plan([ROOT])['packages'][0]['security']
        self.assertEqual(info['status'], 'unsigned')
        self.assertFalse(info['reviews'][0]['active'])
        self.call(BASE + '/trust', self.pin, 'admin', 409)

    def test_attach_to_publication_and_integrity(self):
        raw = self.raw[LIFE + '/manifest'].decode()
        inputs = dict(source='demo', namespace='official', id='life', license='MIT', rating='general')
        with patch.object(fixture.resource_library, 'source_snapshot', return_value=({'life': raw}, 'v1')):
            plan = self.call(BASE + '/publish/preview', inputs, 'admin')
            self.assertEqual(plan['release']['release_digest'], self.doc['release_digest'])
            path = BASE + '/publish/' + plan['plan_id'] + '/attest'
            bad = deepcopy(self.doc['attestations'])
            bad[0]['statement']['type'] = 'authorship'
            self.call(path, dict(attestations=bad), 'admin', 400)
            ready = self.call(path, dict(attestations=self.doc['attestations']), 'admin')
            self.call(BASE + '/publish/' + ready['plan_id'] + '/confirm', {}, 'admin')
        self.assertEqual(self.sent[0]['attestations'], self.doc['attestations'])

    def test_explicit_peer_repair_cannot_replace_lock_or_install_corrupt_bytes(self):
        result = self.apply(self.plan([ROOT]))
        with database() as manager:
            manager.db.execute('DELETE FROM blobs WHERE sha=?', (self.doc['sha256'],))
        path = fixture.PROFILE + '/repair?lock_id=' + result['lock_id']
        with patch('workshop.swarm.configured', return_value=True), patch('workshop.swarm.fetch') as fetch:
            self.call(path, {'confirm': False}, 'admin', 422)
            fetch.assert_not_called()
            fetch.return_value = b'broken'
            self.call(path, {'confirm': True}, 'admin', 409)
            fetch.return_value = self.raw[LIFE + '/manifest']
            ok = self.call(path, {'confirm': True}, 'admin')
            self.assertEqual(ok['restored'], 1)
            self.assertEqual(ok['lock_id'], result['lock_id'])

    def test_fresh_machine_with_real_peer_and_no_live_registry(self):
        result = self.apply(self.plan())
        doc = self.call(fixture.PROFILE + '/transfer?lock_id=' + result['lock_id'], token='admin')
        self.assertNotIn('http', json.dumps(doc))
        data = snapshot('药铺', result['lock_id'], [p['release_digest'] for p in doc['packages']])
        self.requests.clear()
        with Seed(('127.0.0.1', 0), data) as seed, TemporaryDirectory() as home, patch.dict(
                os.environ, STORY_WORKSHOP_HOME=home, STORY_REGISTRIES='{}',
                STORY_SWARM_PEERS=json.dumps(['127.0.0.1:' + str(seed.server_address[1])])):
            thread = Thread(target=seed.serve_forever, daemon=True)
            thread.start()
            try:
                payload = dict(profile_id='副本', document=doc)
                path = BASE + '/transfer/preview'
                with patch('workshop.swarm.fetch', side_effect=AssertionError('preview must not download')):
                    with patch.dict(doc['packages'][0], {'license': 'changed'}):
                        self.call(path, payload, 'admin', 409)
                    plan = self.call(path, payload, 'admin')
                self.assertFalse(any(p['cached'] for p in plan['packages']))
                self.call(BASE + '/trust', self.pin, 'admin')
                receipt = self.apply(plan)
                with database() as manager:
                    self.assertEqual(len(manager.manifests('副本', receipt['lock_id'])), 5)
                    self.assertEqual(manager.blob(self.doc['sha256']), self.raw[LIFE + '/manifest'])
                relay = snapshot('副本', receipt['lock_id'], [p['release_digest'] for p in doc['packages']])
                self.assertEqual(relay, data)
                self.assertFalse(self.requests)
            finally:
                seed.shutdown()
                thread.join(3)

    def test_portable_mirror_revalidates_release_and_uses_only_its_token(self):
        initial = self.apply(self.plan())
        doc = self.call(fixture.PROFILE + '/transfer?lock_id=' + initial['lock_id'], token='admin')
        with TemporaryDirectory() as home, patch.dict(os.environ, STORY_WORKSHOP_HOME=home,
                STORY_REGISTRIES=json.dumps({'mirror': fixture.MIRROR})):
            self.requests.clear()
            plan = self.call(BASE + '/transfer/preview', dict(profile_id='镜像', document=doc, mirror='mirror'), 'admin')
            self.assertFalse(self.requests)
            with patch.dict(self.mirror, {LIFE: dict(self.doc, release_digest='a' * 64)}):
                self.apply(plan, 409)
            self.call(BASE + '/trust', self.pin, 'admin')
            self.apply(plan)
            self.assertTrue(self.requests)
            self.assertTrue(all((site, token) == (fixture.MIRROR, 'other-secret') for site, token, _ in self.requests))
