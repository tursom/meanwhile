"""Exercise profile activation against the v2 compiler and a temporary index."""

from contextlib import nullcontext
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from meanwhile.contracts.packaging import digest, fingerprint, provides, release_digest, serialize
from meanwhile.sdk import Blueprint, field
from . import local, swarm, transfer
from .locks import Conflict
from .manager import database, profile_manifests
from .remote import Registry
from .storage import PersonalScope, personal, scope


def package(name, kind, data, *deps):
    return dict(format='meanwhile.package/2', id=name, package_id=str(uuid4()), version='1.0.0',
                requires={p['id']: p['version'] for p in deps}, dependency_ids={p['id']: p['package_id'] for p in deps},
                resources=[dict(id=f'{name}.Item', resource_id=str(uuid4()), resource_version='1.0.0',
                                type=kind, data=data)])


def preview(manager, *packages, decisions=None, base_lock=None):
    return local.preview(manager, None, profile_id='demo', manifests=list(map(serialize, packages)),
                         workspace=[], decisions=decisions or {}, exclude=[], base_lock=base_lock)


class ProfileTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, STORY_WORKSHOP_HOME=str(self.root / 'standalone')))
        self.schema = package('notes', 'core.ResourceType', {'fields': {'value': {'type': 'integer'}}})
        self.a = package('first', 'notes.Item', {'value': 1}, self.schema)
        self.b = package('second', 'notes.Item', {'value': 2}, self.schema)
        self.a['resources'][0]['coexistence'] = 'parallel'
        self.b['resources'][0].update(resource_id=self.a['resources'][0]['resource_id'],
                                     resource_version='2.0.0', coexistence='parallel')

    def test_parallel_requires_decision_and_is_replayed(self):
        with database() as manager:
            sources = self.a, self.b, self.schema
            plan = preview(manager, *sources)
            self.assertFalse(plan['ready'])
            conflict, = plan['conflicts']
            chosen = preview(manager, *sources, decisions={conflict['id']: 'parallel'})
            self.assertTrue(chosen['ready'], chosen['errors'])
            result = manager.apply(chosen['plan_id'])
            self.assertEqual(manager.apply(chosen['plan_id']), result)
            self.assertEqual(manager.manifests('demo', result['lock_id']), {p['id']: p for p in sources})
            self.assertEqual(preview(manager, base_lock=result['lock_id'])['bindings'], chosen['bindings'])

    def test_same_version_with_different_definition_cannot_coexist(self):
        self.b['resources'][0]['resource_version'] = '1.0.0'
        with database() as manager:
            sources = self.a, self.b, self.schema
            conflict, = preview(manager, *sources)['conflicts']
            self.assertEqual(conflict['kind'], 'resource')
            self.assertTrue(all(o.get('disabled') for o in conflict['options']))
            self.assertFalse(preview(manager, *sources, decisions={conflict['id']: 'parallel'})['ready'])

    def test_explicit_rebinding_preserves_original_and_rollback(self):
        self.a['resources'][0].update(coexistence='singleton', accepts=['2.0.0'])
        with database() as manager:
            first = manager.apply(preview(manager, self.schema, self.a)['plan_id'])['lock_id']
            conflict, = preview(manager, self.b, base_lock=first)['conflicts']
            choice, = [o for o in conflict['options'] if not o.get('disabled')]
            chosen = preview(manager, self.b, base_lock=first, decisions={conflict['id']: choice['id']})
            second = manager.apply(chosen['plan_id'])['lock_id']
            resolved = manager.manifests('demo', second)
            self.assertEqual(resolved['first']['resources'][0]['data'], {'value': 2})
            self.assertEqual(json.loads(manager.blob(fingerprint(self.a))), self.a)
            rollback = manager.plan('rollback', 'demo')
            self.assertEqual(manager.apply(rollback['plan_id'])['lock_id'], first)
            self.assertEqual(manager.manifests('demo', first)['first'], self.a)

    def test_native_errors_and_exact_dependency_identity(self):
        bad = Blueprint('invalid').component('Counter', target='node', fields={'value': field('int')},
                                             edge_index=True).document()
        with database() as manager:
            plan = preview(manager, package('invalid', 'core.Blueprint', bad))
            self.assertIsNone(plan['plan_id'])
            self.assertIn('SCHEMA_INVALID', str(plan['errors']))
            for change in (dict(package_id=str(uuid4())), dict(version='1.0.1')):
                plan = preview(manager, self.a, dict(self.schema, **change))
                self.assertIn('缺少 notes', str(plan['errors']))
            self.assertFalse(manager.profiles()['items'])

    @staticmethod
    def portable(doc, *deps):
        raw = serialize(doc).encode()
        pins = {dep['id']: {key: dep[key] for key in ('namespace', 'version', 'sha256')} for dep in deps}
        entry = dict(format='meanwhile.release/2', namespace='alice', id=doc['id'], version=doc['version'],
                     package_id=doc['package_id'], provides=provides(doc), requires=pins, license='MIT',
                     rating='general', digest=fingerprint(doc), size=len(raw), sha256=digest(raw))
        entry['release_digest'] = release_digest(entry, {d['id']: d['release_digest'] for d in deps})
        return entry

    def test_transfer_rejects_consistent_hashes_with_wrong_dependency_uuid(self):
        self.a['dependency_ids']['notes'] = str(uuid4())
        dep = self.portable(self.schema)
        root = self.portable(self.a, dep)
        document = dict(format='meanwhile.transfer/1', roots=['first'], packages=[root, dep])
        blobs = {m['id']: serialize(m).encode() for m in (self.a, self.schema)}
        with (database() as manager, patch.object(swarm, 'configured', return_value=True),
              patch.object(swarm, 'fetch', side_effect=lambda row: blobs[row['id']])):
            plan = transfer.preview(manager, 'demo', document)
            with self.assertRaisesRegex(ValueError, '包身份'):
                manager.apply(plan['plan_id'])
            self.assertIsNone(manager.blob(dep['sha256']))
            self.assertFalse(manager.profiles()['items'])

    def test_transfer_and_repair_verify_before_publishing(self):
        doc = package('demo', 'core.Blueprint', Blueprint('demo').document())
        raw = serialize(doc).encode()
        entry = self.portable(doc)
        document = dict(format='meanwhile.transfer/1', roots=['demo'], packages=[entry])
        with database() as manager, patch.object(swarm, 'configured', return_value=True), \
                patch.object(swarm, 'fetch', side_effect=[raw, b'corrupt', raw]):
            plan = transfer.preview(manager, 'demo', document)
            lock = manager.apply(plan['plan_id'])['lock_id']
            manager.db.execute('DELETE FROM blobs')
            with self.assertRaises(Conflict):
                manager.repair('demo', lock)
            self.assertIsNone(manager.blob(entry['sha256']))
            self.assertEqual(manager.repair('demo', lock)['restored'], 1)
            self.assertEqual(manager.manifests('demo', lock), {'demo': doc})

    def test_private_index_permissions_owner_and_epoch(self):
        user = PersonalScope(self.root, 'site', 'alice', 'manage', 1, nullcontext, nullcontext,
                             frozenset({'workshop'}))
        for denied in (replace(user, kind='game'), replace(user, features=frozenset())):
            with self.assertRaises(PermissionError), personal(denied):
                self.fail('unexpected access')
        with personal(user), database() as manager:
            self.assertEqual(Registry.sources(), {})
            with self.assertRaises(PermissionError):
                manager.change_source('dev', None, 'http://localhost')
            plan = preview(manager, self.schema)
            with personal(replace(user, epoch=2)), database() as other:
                with self.assertRaises(PermissionError):
                    manager.profiles()
                with self.assertRaises(FileNotFoundError):
                    other.apply(plan['plan_id'])
            lock = manager.apply(plan['plan_id'])['lock_id']
            with profile_manifests('demo', lock) as manifests:
                self.assertEqual(manifests, {'notes': self.schema})
        self.assertIsNone(scope())
        with personal(replace(user, user_id='bob')), self.assertRaises(PermissionError), database():
            self.fail('another user opened the private index')
        self.assertFalse((self.root / 'standalone').exists())
