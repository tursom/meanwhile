"""Request-boundary cache tests against private content manifests."""

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ADMIN_DIR = Path(__file__).resolve().parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))

import engine_bridge as bridge  # noqa: E402
import resource_library  # noqa: E402
from engine_bridge import setting  # noqa: E402
from test_admin import PrivateAdminTestCase  # noqa: E402


class CacheTest(PrivateAdminTestCase):
    def cached(self):
        return {
            'library': setting.library(),
            'world': setting.world('fantasy'),
            'story': setting.story('herbalist'),
        }

    def assert_cache(self, before, *, reloaded):
        after = self.cached()
        for key, value in before.items():
            with self.subTest(cache=key):
                self.assertEqual(after[key] is not value, reloaded)
        return after

    def test_unchanged_requests_and_force(self):
        before = self.cached()
        (self.content / 'fantasy/draft.yaml').write_text('unfinished: [', encoding='utf-8')
        with patch.object(bridge.contracts, 'source_digest', return_value=bridge.contracts.SOURCE_DIGEST) as digest:
            bridge.get_overview()
            bridge.story_creation_form('herbalist')
            self.assertEqual(digest.call_count, 2)
            self.assert_cache(before, reloaded=False)
        bridge.refresh_engine_caches(force=True)
        after = self.assert_cache(before, reloaded=True)
        bridge.refresh_engine_caches()
        self.assert_cache(after, reloaded=False)

    def test_manifest_replacement_preserving_size_and_mtime(self):
        view = resource_library.list_resources()
        story = self.source_resource(view, 'fantasy.Story')
        story['data']['name'] = 'first'
        resource_library.edit_package('fantasy', view['revision'], resource=story, save=True)
        bridge.refresh_engine_caches()
        before = self.cached()
        self.assertEqual(before['story'].name, 'first')

        path = self.content / 'fantasy/package.yaml'
        info = path.stat()
        staged = path.with_suffix('.tmp')
        staged.write_bytes(path.read_bytes().replace(b'first', b'other'))
        os.utime(staged, ns=(info.st_atime_ns, info.st_mtime_ns))
        staged.replace(path)
        stories = {item['id']: item for item in bridge.list_stories()}
        self.assertEqual(stories['herbalist']['name'], 'other')
        self.assert_cache(before, reloaded=True)

    def test_removed_and_restored_package_updates_story_index(self):
        before = self.cached()
        path = self.content / 'fantasy/package.yaml'
        parked = self.base / 'parked.yaml'
        path.rename(parked)
        self.assertNotIn('herbalist', [s['id'] for s in bridge.list_stories()])
        with self.assertRaisesRegex(ValueError, '未知故事'):
            bridge.story_creation_form('herbalist')
        with self.assertRaisesRegex(ValueError, '未知世界'):
            setting.world('fantasy')
        parked.rename(path)
        self.assertIn('herbalist', [s['id'] for s in bridge.list_stories()])
        self.assert_cache(before, reloaded=True)

    def test_player_story_refresh_and_frozen_save(self):
        self.cached()
        view = resource_library.list_resources()
        forests = {}
        players = self.base / 'player_content'
        for _ in range(2):
            view = resource_library.create_package(view['revision'], '森林故事')
            key = view['created_package']
            draft = view['manifests'][key]['data']
            forests[key] = draft['package_id']
            draft['requires'] = dict.fromkeys(('narrative', 'fantasy', 'shared'), '1.0.0')
            draft['resources'].append({
                'id': f'{key}.Story', 'type': 'narrative.Story',
                'data': {'name': '森林', 'slug': key, 'world': 'fantasy.World', 'cast': {'traveler': 'shared.tursom'},
                         'initial_control': 'traveler', 'default_start': '开篇', 'starts': {'开篇': {'scene': 'porch'}}},
            })
            view = resource_library.edit_package(key, view['revision'], raw=json.dumps(draft), save=True)
        forest_a, forest_b = forests
        stories = {s['id']: s['name'] for s in bridge.list_stories()}
        self.assertEqual({stories[key] for key in forests}, {'森林'})
        original = bridge.create_new_save('私有档', forest_b)['head_detail']['snapshot']
        packages = original['resources']['catalog']['packages']
        self.assertEqual(packages.keys() & forests.keys(), {forest_b})
        self.assertEqual(packages[forest_b]['package_id'], forests[forest_b])
        path = players / forest_b / 'package.yaml'
        path.write_text(path.read_text(encoding='utf-8').replace('森林', '密林'), encoding='utf-8')
        stories = {s['id']: s['name'] for s in bridge.list_stories()}
        self.assertEqual(stories[forest_b], '密林')
        self.assertEqual(stories[forest_a], '森林')
        path.unlink()
        self.assertEqual({s['id'] for s in bridge.list_stories()} & forests.keys(), {forest_a})
        saved = bridge.get_save_node('私有档', 0)['snapshot']
        self.assertEqual(setting.pinned_story(saved).name, '森林')
        self.assertEqual(saved, original)

    def test_dependency_edit_updates_templates_and_rejects_stale_revision(self):
        before = self.cached()
        view = resource_library.list_resources()
        extra = {'id': 'shared.extra', 'type': 'narrative.Character', 'data': {'identity': {'name': '旅客'}}}
        self.assertNotIn(extra['id'], bridge.story_creation_form('herbalist')['templates'])
        saved = resource_library.edit_package('shared', view['revision'], resource=extra, create=True, save=True)
        self.assertIn(extra['id'], bridge.story_creation_form('herbalist')['templates'])
        self.assertEqual(bridge.story_creation_form('herbalist', player=extra['id'])['player'], extra['id'])
        self.assert_cache(before, reloaded=True)
        with self.assertRaises(resource_library.RevisionConflict):
            resource_library.edit_package('fantasy', view['revision'], raw=view['manifests']['fantasy']['raw'], save=True)
        resource_library.edit_package('shared', saved['revision'], raw=view['manifests']['shared']['raw'], save=True)
        self.assertNotIn(extra['id'], bridge.story_creation_form('herbalist')['templates'])
        with self.assertRaisesRegex(ValueError, 'shared.extra'):
            bridge.story_creation_form('herbalist', player=extra['id'])

    def test_preview_and_save_only_affect_future_snapshots(self):
        original = bridge.create_new_save('原档', 'herbalist')['head_detail']['snapshot']
        before = self.cached()
        view = resource_library.list_resources()
        world = self.source_resource(view, 'fantasy.World')
        world['data']['overrides']['shared.anna']['identity']['name'] = '新店主'
        preview = resource_library.edit_package('fantasy', view['revision'], resource=world)
        self.assertTrue(preview['valid'], preview)
        bridge.get_overview()
        self.assert_cache(before, reloaded=False)
        resource_library.edit_package('fantasy', view['revision'], resource=world, save=True)
        updated = bridge.create_new_save('新档', 'herbalist', switch_to=False)['head_detail']['snapshot']
        self.assert_cache(before, reloaded=True)
        self.assertEqual(updated['characters']['keeper']['profile']['identity']['name'], '新店主')
        self.assertNotEqual(original['characters']['keeper']['profile']['identity']['name'], '新店主')
        self.assertEqual(bridge.get_save_node('原档', 0)['snapshot'], original)

    def test_broken_manifest_does_not_serve_cached_story_and_can_be_repaired(self):
        before = self.cached()
        path = self.content / 'fantasy/package.yaml'
        original = path.read_text(encoding='utf-8')
        path.write_text(original.replace('id: fantasy\n', 'id: other\n', 1), encoding='utf-8')
        for request in (bridge.get_overview, bridge.list_stories):
            with self.subTest(request=request), self.assertRaises(ValueError):
                request()
        broken = resource_library.list_resources()
        self.assertFalse(broken['validation']['valid'])
        resource_library.edit_package('fantasy', broken['revision'], raw=original, save=True)
        bridge.story_creation_form('herbalist')
        self.assert_cache(before, reloaded=True)

    def test_rules_mismatch_repeatedly_blocks_requests_and_writes(self):
        bridge.create_new_save('保留档', 'herbalist')
        with patch.object(bridge.contracts, 'source_digest', return_value='changed'):
            for force in (False, True, False):
                with self.assertRaisesRegex(ValueError, '已变更.*重启'):
                    bridge.refresh_engine_caches(force=force)
            with self.assertRaisesRegex(ValueError, '重启'):
                bridge.delete_save('保留档')
        with patch.object(bridge.contracts, 'source_digest', side_effect=OSError('missing')):
            with self.assertRaisesRegex(ValueError, '无法读取.*重启'):
                bridge.list_saves()
        self.assertTrue(bridge.get_save_detail('保留档')['active'])

    def test_failed_replace_leaves_original_and_cache_intact(self):
        before = self.cached()
        path = self.content / 'fantasy/package.yaml'
        raw = path.read_text(encoding='utf-8')
        names = set(path.parent.iterdir())
        revision = resource_library.list_resources()['revision']
        with patch.object(os, 'replace', side_effect=OSError('replace failed')):
            with self.assertRaisesRegex(OSError, 'replace failed'):
                resource_library.edit_package('fantasy', revision, raw=raw + '\n# draft\n', save=True)
        self.assertEqual(path.read_text(encoding='utf-8'), raw)
        self.assertEqual(set(path.parent.iterdir()), names)
        bridge.refresh_engine_caches()
        self.assert_cache(before, reloaded=False)


if __name__ == '__main__':
    unittest.main()
