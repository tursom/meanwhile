"""Studio maintenance through the real server middleware, on temporary slots only."""

from concurrent.futures import ThreadPoolExecutor
import os
from unittest.mock import patch

from story_server import maintenance
from story_server.service import bridge, story
from story_server.test_http import IsolatedHTTP, MAIN, SAVE, SIDE


STATUS = SAVE + '/maintenance'
ACTION = MAIN + '/maintenance/'
SOURCE = '/api/v1/saves/origin/maintenance/source'


class MaintenanceHTTP(IsolatedHTTP):
    features = frozenset({'maintenance'})

    def setUp(self):
        super().setUp()
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        bridge.fork_branch('测试档', 'side')
        bridge.create_new_save('origin', 'old-town', start='春节')
        self.hot = story.slot('测试档')
        self.cold = self.hot.with_suffix('.sqlite.zst')
        self.initial = self.call(MAIN + '/context')
        self.body = {'confirm': True, 'version': self.initial['version']}

    def admin(self, path, body=None, expected=200):
        return self.call(path, body, 'admin', expected)

    def invite(self):
        result = self.admin(SOURCE + '?node=0')
        self.assertEqual([c['id'] for c in result['candidates']], ['anna'])
        self.assertIn('polar_bear_doll', [i['id'] for i in result['candidates'][0]['items']])
        self.assertNotIn('profile', result['candidates'][0])
        return {**self.body, 'alias': 'guest', 'who': 'anna',
                **{k: v for k, v in result.items() if k.startswith('source')}}

    def test_manage_permissions_and_explicit_confirmation(self):
        self.assertEqual(self.call(STATUS, token='manage')['sources'], ['origin'])
        for path in [STATUS, SOURCE, *(ACTION + op for op in ('archive', 'restore', 'visit', 'depart'))]:
            body = self.body if path.startswith(ACTION) else None
            for token, code in ((None, 401), ('game', 403), ('author', 403)):
                self.call(path, body, token, code)
        self.admin(ACTION + 'archive', {'version': self.body['version']}, 422)
        self.admin(ACTION + 'archive', {**self.body, 'confirm': False}, 400)
        for extra in ({'confirm': 1}, {'branch': 'side'}, {'inactive': True}, {'version': ''}):
            self.admin(ACTION + 'archive', {**self.body, **extra}, 422)
        self.assertTrue(self.hot.exists())

    def test_archive_loan_and_failed_restore_preserve_original(self):
        before = self.hot.read_bytes()
        with patch.dict(os.environ, STORY_DISK_USER_BYTES='0'):
            with patch.dict(os.environ, STORY_ARCHIVE_BYTES='0'):
                self.admin(ACTION + 'archive', self.body, 507)
            self.assertEqual(self.hot.read_bytes(), before)
            self.call(ACTION + 'archive', self.body, 'manage')
            cold = self.cold.read_bytes()
            self.assertLess(len(cold), len(before))
            self.admin(ACTION + 'restore', self.body, 507)
            self.admin(STATUS + '/source', expected=507)
            self.assertEqual(self.cold.read_bytes(), cold)
            self.assertFalse(self.hot.exists())
            self.assertTrue(self.admin(STATUS)['archived'])

    def test_revocation_after_staging_does_not_thaw_or_append(self):
        invite = self.invite()
        self.admin(ACTION + 'archive', self.body)
        before = self.cold.read_bytes()
        append = maintenance.tree.append

        def revoke(*args, **kwargs):
            node = append(*args, **kwargs)
            self.accounts.logout(self.principal)
            return node

        with patch.object(maintenance.tree, 'append', revoke):
            self.admin(ACTION + 'visit', invite, 401)
        self.assertEqual(self.cold.read_bytes(), before)
        self.assertFalse(self.hot.exists())
        self.assertFalse(any(path.is_dir() for path in self.slots.iterdir()))

    def test_whole_save_round_trip_preserves_checkout_and_versions(self):
        before = self.hot.read_bytes()
        side = self.call(SIDE + '/context')['version']
        wrong = {**self.body, 'version': side}
        self.admin(ACTION + 'archive', wrong, 409)
        self.admin(ACTION.replace('/main/', '/absent/') + 'archive', self.body, 404)
        self.assertEqual(self.admin(STATUS), {'archived': False, 'sources': ['origin']})
        result = self.admin(ACTION + 'archive', self.body)
        self.assertEqual(result['version'], self.body['version'])
        self.assertTrue(self.admin(STATUS)['archived'])
        self.admin(ACTION + 'archive', self.body, 400)
        self.admin(ACTION + 'restore', wrong, 409)
        self.assertFalse(self.hot.exists())
        self.assertTrue(self.cold.exists())
        self.assertFalse(self.admin(ACTION + 'restore', self.body)['archived'])
        self.assertEqual(self.hot.read_bytes(), before)
        self.assertFalse(self.cold.exists())
        self.admin(ACTION + 'restore', self.body, 400)
        self.assertEqual(self.call(SIDE + '/context')['version'], side)
        self.assertEqual(self.admin(SAVE)['active_branch'], 'side')
        self.assertEqual(story.active_name(), 'origin')

    def test_unsafe_source_and_ambiguous_target_are_not_touched(self):
        link = story.slot('linked')
        link.symlink_to(story.slot('origin'))
        self.assertNotIn('linked', self.admin(STATUS)['sources'])
        self.admin(ACTION + 'visit', dict(self.invite(), source='linked'), 400)
        before = self.hot.read_bytes()
        self.cold.write_bytes(b'not a valid archive')
        for operation in ('archive', 'restore'):
            self.admin(ACTION + operation, self.body, 400)
        self.assertEqual(self.hot.read_bytes(), before)
        self.assertEqual(self.cold.read_bytes(), b'not a valid archive')

    def test_cold_travel_from_history_then_depart_on_inactive_branch(self):
        bridge.control_save('origin', 'anna')
        origin = '/api/v1/saves/origin/branches/main'
        version = self.call(origin + '/context')['version']
        self.admin(origin + '/maintenance/archive', {'version': version, 'confirm': True})
        archived = story.slot('origin').with_suffix('.sqlite.zst')
        before = archived.read_bytes()
        self.assertEqual(self.admin(SOURCE)['source_node'], 1)
        request = dict(self.invite(), mode='travel', memories=True, relationship=True, items=['polar_bear_doll'])
        self.admin(ACTION + 'archive', self.body)
        result = self.admin(ACTION + 'visit', request)
        self.assertTrue(self.hot.exists())
        self.assertEqual(result['version'], self.call(MAIN + '/context')['version'])
        self.assertEqual(result['step'], 1)
        state = self.admin(SAVE + '/nodes/1')['snapshot']
        self.assertEqual(state['visitors']['guest']['source_node'], 0)
        self.assertTrue(state['visitors']['guest']['keep_memories'])
        self.assertIn('guest->traveler', state['relationships'])
        self.assertEqual(state['characters']['guest']['inventory'], ['guest__polar_bear_doll'])
        self.admin(ACTION + 'depart', dict(self.body, alias='guest'), 409)
        done = self.admin(ACTION + 'depart', dict(self.body, version=result['version'], alias='guest'))
        self.assertEqual(done['version'], self.call(MAIN + '/context')['version'])
        final = self.admin(SAVE + '/nodes/2')['snapshot']
        self.assertNotIn('guest', final['characters'])
        self.assertNotIn('guest__polar_bear_doll', final['items'])
        self.assertEqual(final['world'], self.admin(SAVE + '/nodes/0')['snapshot']['world'])
        self.assertEqual(self.call(SIDE + '/context')['node'], 0)
        self.assertEqual(self.admin(SAVE)['active_branch'], 'side')
        self.assertEqual(story.active_name(), 'origin')
        self.assertEqual(archived.read_bytes(), before)

    def test_rejected_writes_do_not_thaw_or_append(self):
        request = self.invite()
        self.admin(ACTION + 'archive', self.body)
        before = self.cold.read_bytes()
        for extra in ({'source': '../other'}, {'source': '测试档'}, {'who': 'tursom'}, {'alias': 'keeper'},
                      {'memories': True}, {'mode': 'travel', 'items': ['missing']}, {'source_node': 7}):
            self.admin(ACTION + 'visit', {**request, **extra}, 400)
        self.admin(ACTION + 'visit', dict(request, source_node=False), 422)
        self.admin(ACTION + 'visit', dict(request, version='0' * 16), 409)
        self.admin(ACTION + 'depart', dict(self.body, alias='keeper'), 400)
        bridge.delete_save('origin')
        bridge.create_new_save('origin', 'old-town', start='春节')
        self.admin(ACTION + 'visit', request, 409)
        self.assertEqual(self.cold.read_bytes(), before)
        self.assertFalse(self.hot.exists())

    def test_only_one_concurrent_guest_and_no_controlled_departure(self):
        request = self.invite()
        with ThreadPoolExecutor(2) as pool:
            results = pool.map(lambda _: self.admin(ACTION + 'visit', request, None), range(2))
            self.assertCountEqual(results, [200, 409])
        state = self.admin(SAVE + '/nodes/1')['snapshot']
        self.assertEqual(state['visitors']['guest']['memories'], [])
        self.assertEqual(state['characters']['guest']['inventory'], [])
        bridge.checkout_branch('测试档', 'main')
        bridge.control_save('测试档', 'guest')
        version = self.call(MAIN + '/context')['version']
        self.admin(ACTION + 'depart', dict(self.body, version=version, alias='guest'), 400)
        self.assertEqual(self.call(MAIN + '/context')['version'], version)
