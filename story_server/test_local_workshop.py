"""Local import, conflict decisions and activation through the real management API."""

import json
import os
from unittest.mock import patch
from uuid import uuid4

from story_server.test_http import IsolatedHTTP
from workshop.manager import database
import resource_library
import resource_catalog


BASE = '/api/v1/workshop'
SPELL = '0194a72e-7c80-7b25-8c6e-5f1a3d927846'


def package(key, *items, **dependencies):
    return dict(format='meanwhile.package/2', package_id=str(uuid4()), id=key, version='1.0.0',
                requires={k: p['version'] for k, p in dependencies.items()},
                dependency_ids={k: p['package_id'] for k, p in dependencies.items()}, resources=list(items))


def spell(key, version, damage, *, mode='parallel', accepts=()):
    return dict(id=f'{key}.Fireball', resource_id=SPELL, resource_version=version, type='magic.Spell',
                data={'damage': damage}, coexistence=mode, accepts=list(accepts))


class LocalHTTP(IsolatedHTTP):
    features = frozenset({'workshop'})

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, STORY_REGISTRIES='{}'))
        self.magic = package('magic', dict(id='magic.Spell', resource_id=str(uuid4()), resource_version='1.0.0',
                             type='core.ResourceType', data={'fields': {'damage': {'type': 'integer'}}}))
        self.a = package('anna', spell('anna', '1.0.0', 50), magic=self.magic)
        self.b = package('bob', spell('bob', '2.0.0', 80), magic=self.magic)

    def preview(self, *sources, expected=200, **kwargs):
        body = dict(profile_id='双法术', manifests=[json.dumps(m) for m in sources], **kwargs)
        return self.call(BASE + '/local/preview', body, 'admin', expected)

    def apply(self, plan, expected=200):
        return self.call(BASE + '/plans/' + plan['plan_id'] + '/apply', {}, 'admin', expected)

    def test_manual_parallel_replay_and_frozen_story(self):
        src = [self.magic, self.a, self.b, *(resource_catalog.parse_manifest(
            (resource_catalog.ROOT / key / 'package.yaml').read_text(encoding='utf-8'))
            for key in ('narrative', 'human', 'life', 'shared', 'fantasy'))]
        plan = self.preview(*src)
        self.assertFalse(plan['ready'])
        self.assertIsNone(plan['plan_id'])
        self.assertFalse(plan['errors'])
        conflict, = plan['conflicts']
        self.assertTrue(all('disabled' in option for option in conflict['options'][1:]))
        self.assertIn('50', str(conflict['paths']))
        self.assertIn('80', str(conflict['paths']))
        chosen = self.preview(*src, decisions={conflict['id']: 'parallel'})
        self.assertTrue(chosen['ready'], chosen['errors'])
        versions = [b['resource_version'] for b in chosen['bindings'] if b['resource_id'] == SPELL]
        self.assertEqual(versions, ['1.0.0', '2.0.0'])
        result = self.apply(chosen)
        self.assertEqual(self.apply(chosen), result)
        self.assertFalse(self.preview(*src, expected=409).get('ready'))
        with patch.object(resource_library, 'source_snapshot', side_effect=AssertionError('unexpected live lookup')):
            response = self.call('/api/v1/saves/new', dict(name='法术', story_id='herbalist', profile_id='双法术',
                                 lock_id=result['lock_id'], casting={'packages': ['anna', 'bob']}), 'admin')
        resources = response['head_detail']['snapshot']['resources']['catalog']['resources']
        for name, damage in [('anna', 50), ('bob', 80)]:
            entry = resources[name + '.Fireball']
            self.assertEqual(entry['resource_id'], SPELL)
            self.assertEqual(entry['data']['damage'], damage)
        restored = self.preview(base_lock=result['lock_id'])
        self.assertTrue(restored['ready'])
        self.assertEqual(restored['bindings'], chosen['bindings'])

    def test_exact_collision_and_exclusion(self):
        self.b['resources'][0]['resource_version'] = '1.0.0'
        src = [self.magic, self.a, self.b]
        bad = self.preview(*src)
        row, = bad['conflicts']
        self.assertTrue(all(option.get('disabled') for option in row['options']))
        self.assertFalse(self.preview(*src, decisions={row['id']: 'parallel'})['ready'])
        omit = next(r['key'] for r in bad['roots'] if 'bob' in r['label'])
        fixed = self.preview(*src, exclude=[omit])
        self.assertTrue(fixed['ready'])
        self.assertEqual({p['id'] for p in fixed['packages']}, {'anna', 'magic'})
        self.assertFalse(self.preview(*src)['ready'])

    def test_compatible_choice_and_rollback(self):
        self.a['resources'][0].update(coexistence='singleton', accepts=['2.0.0'])
        first = self.apply(self.preview(self.magic, self.a))
        old = first['lock_id']
        conflict, = self.preview(self.b, base_lock=old)['conflicts']
        option, = [o for o in conflict['options'] if not o.get('disabled')]
        self.assertIn('2.0.0', option['label'])
        chosen = self.preview(self.b, base_lock=old, decisions={conflict['id']: option['id']})
        second = self.apply(chosen)['lock_id']
        with database() as manager:
            self.assertEqual(manager.manifests('双法术', second)['anna']['resources'][0]['data']['damage'], 80)
            self.assertEqual(json.loads(manager.blob(next(p['sha256'] for p in chosen['packages']
                             if p['id'] == 'anna'))), self.a)
        undo = self.call(BASE + '/plans', {'action': 'rollback', 'profile_id': '双法术'}, 'admin')
        self.assertEqual(self.apply(undo)['lock_id'], old)
        with database() as manager:
            self.assertEqual(manager.manifests('双法术', old)['anna']['resources'][0]['data']['damage'], 50)

    def test_exclusive_package_versions_and_stale_plan(self):
        older = self.preview(self.magic, self.a)
        newer = {**self.magic, 'version': '2.0.0'}
        self.b['requires']['magic'] = '2.0.0'
        src = [self.magic, self.a, newer, self.b]
        plan = self.preview(*src)
        conflict, = [c for c in plan['conflicts'] if c['kind'] == 'package']
        self.assertIn('bob', str(conflict['paths']))
        self.assertIn('anna', str(conflict['paths']))
        choice = next(o for o in conflict['options'] if '停用' in o['label'] and 'anna' in o['label'])
        fixed = self.preview(*src, decisions={conflict['id']: choice['id']})
        self.assertEqual({p['id'] for p in fixed['packages']}, {'magic', 'bob'})
        self.apply(fixed)
        self.apply(older, 409)

    def test_ambiguous_source_and_existing_exact_dependency(self):
        other = {**self.magic, 'name': '另一份原文'}
        plan = self.preview(self.a, self.magic, other)
        self.assertIn('多个原文摘要', str(plan['errors']))
        omit = next(r['key'] for r in plan['roots'] if '另一份原文' in r['label'])
        first = self.preview(self.a, self.magic, other, exclude=[omit])
        lock = self.apply(first)['lock_id']
        original = next(p['sha256'] for p in first['packages'] if p['id'] == 'magic')
        second = self.preview(other, base_lock=lock, exclude=[original])
        self.assertFalse(second['ready'])
        self.assertIn('anna', str(second['conflicts']))

    def test_choice_does_not_transfer_to_different_providers(self):
        src = [self.magic, self.a, self.b]
        conflict, = self.preview(*src)['conflicts']
        decisions = {conflict['id']: 'parallel'}
        self.assertTrue(self.preview(*src, decisions=decisions)['ready'])
        extra = package('other', spell('other', '1.0.0', 50), magic=self.magic)
        self.assertFalse(self.preview(*src, extra, decisions=decisions)['ready'])
        self.magic['resources'][0]['data']['fields']['parent'] = {'type': 'ref'}
        self.a['resources'][0].update(coexistence='singleton', accepts=['2.0.0'])
        blocked, = self.preview(*src)['conflicts']
        self.assertTrue(all(o.get('disabled') for o in blocked['options']))

    def test_missing_provider_dedup_and_no_implicit_workspace(self):
        self.assertIn('缺少 magic', str(self.preview(self.a)['errors']))
        self.b['resources'][0] = spell('bob', '1.0.0', 50)
        plan = self.preview(self.magic, self.b, self.a)
        binding, = [b for b in plan['bindings'] if b['resource_id'] == SPELL]
        self.assertEqual(binding['targets'], ['anna.Fireball', 'bob.Fireball'])
        self.assertTrue(plan['ready'])
        with patch.object(resource_library, 'source_snapshot', side_effect=AssertionError('unexpected live lookup')):
            self.preview(workspace=['fantasy'], expected=422)
        self.assertEqual(self.call(BASE + '/profiles', token='admin')['items'], [])
        self.call(BASE + '/local/preview', {'profile_id': 'other'}, expected=403)
        self.preview({'id': 'legacy', 'version': '1.0.0', 'resources': []}, expected=400)
