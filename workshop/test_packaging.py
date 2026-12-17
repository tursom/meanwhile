"""Wire compatibility at the workshop / registry boundary."""

from unittest import TestCase

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from meanwhile.contracts import packaging
from . import attest, locks, remote


class PackagingTests(TestCase):
    def setUp(self):
        self.manifest = dict(format='meanwhile.package/2', id='sample', version='1.2.3', resources=[],
                             package_id='12345678-1234-1234-1234-123456789012')
        self.release = dict(self.manifest, format='meanwhile.release/2', namespace='author', size=42,
                            sha256='a' * 64, license='许可', digest='d' * 64, rating='general',
                            description='', requires={}, provides=[])
        del self.release['resources']

    def test_release_identity_vector(self):
        children = {'other': 'b' * 64, 'base': 'c' * 64}
        expected = '92f41cf91fbf31f2e22f40295aa017ff40d9970fae06764647203d5e58b72a01'
        self.assertIs(locks.release_digest, packaging.release_digest)
        self.assertEqual(locks.release_digest(self.release, children), expected)
        mirror = dict(self.release, namespace='mirror', description='changed', rating='teen')
        self.assertEqual(locks.release_digest(mirror, dict(reversed(children.items()))), expected)
        self.assertNotEqual(locks.release_digest(mirror, dict(children, base='e' * 64)), expected)
        self.assertNotEqual(locks.release_digest(dict(mirror, license='MIT'), children), expected)

    def test_manifest_rejects_ambiguous_input(self):
        raw = packaging.serialize(self.manifest)
        self.assertEqual(packaging.parse_manifest(raw), self.manifest)
        for invalid in (raw.replace('{', '{"id":"sample",', 1), 'id: &id sample\nname: *id',
                        packaging.serialize(dict(self.manifest, requires={'base': '1.0.0'})),
                        packaging.serialize(dict(self.manifest, extra=True)),
                        packaging.serialize(dict(self.manifest, format='meanwhile.package/1'))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                packaging.parse_manifest(invalid)

    def test_provision_identity_and_ownership(self):
        resource = dict(id='sample.One', resource_id='abcdef01-1234-1234-1234-123456789012',
                        resource_version='1.2.3', type='core.Action', data={'x': 1})
        manifest = dict(self.manifest, resources=[resource])
        provided = packaging.provides(packaging.parse_manifest(packaging.serialize(manifest)))
        resource['metadata'] = {'name': '本地名称'}
        self.assertEqual(provided, packaging.provides(manifest))
        resource['data']['x'] = 2
        self.assertNotEqual(provided, packaging.provides(manifest))
        self.assertIs(remote.Release, packaging.ReleaseDescriptor)
        release = remote.Release.model_validate(dict(self.release, provides=provided))
        self.assertEqual(release.coordinate, 'author/sample@1.2.3')
        for bad in (provided * 2, [dict(provided[0], id='foreign.One')]):
            with self.assertRaises(ValueError):
                remote.Release.model_validate(dict(self.release, provides=bad))

    def test_detached_signature_crosses_legacy_boundary(self):
        self.assertIs(attest.verify, packaging.verify)
        self.release['release_digest'] = locks.release_digest(self.release, {})
        payload = {'subject': attest.subject(self.release)}
        envelope = attest.issue(Ed25519PrivateKey.generate(), 'release', payload)
        self.assertEqual(envelope['statement']['format'], 'meanwhile.attestation/1')
        self.assertEqual(packaging.validate([envelope], self.release), [envelope['statement']])
        envelope['statement']['subject']['version'] = '1.2.4'
        with self.assertRaises(ValueError):
            packaging.verify(envelope)
