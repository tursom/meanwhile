"""Request-boundary cache tests with private copies of engine resources."""

import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ADMIN_DIR = Path(__file__).resolve().parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))

import engine_bridge as bridge  # noqa: E402
from engine_bridge import profiles, setting  # noqa: E402


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.addCleanup(bridge.refresh_engine_caches)
        for module, attr, folder in (
            (profiles, 'CARDS', 'characters'), (profiles, 'PRESETS', 'presets'),
            (setting, 'WORLDS', 'worlds'), (setting, 'STORIES', 'stories'),
        ):
            dest = self.root / folder
            shutil.copytree(getattr(module, attr), dest)
            self.enterContext(patch.object(module, attr, dest))
        self.types = self.root / 'types.yaml'
        shutil.copyfile(bridge.ENGINE_DIR / 'types.yaml', self.types)
        self.enterContext(patch.object(bridge, 'ENGINE_DIR', self.root))
        self.world = setting.WORLDS / 'fantasy'
        bridge.refresh_engine_caches()

    def cached(self):
        return {
            'card': profiles.load_card('anna'),
            'local': setting.local_card('fantasy', 'anna'),
            'world': setting.world('fantasy'),
            'lore': setting.lore('fantasy'),
            'story': setting.story('herbalist'),
        }

    def assert_reloaded(self, before, *keys):
        after = self.cached()
        self.assertEqual({key for key in before if before[key] is not after[key]}, set(keys))
        return after

    def test_unchanged_requests_and_force(self):
        before = self.cached()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('unnecessary digest')):
            bridge.refresh_engine_caches()
            bridge.simulate_lorebook('fantasy', '')
            self.assert_reloaded(before)
        bridge.refresh_engine_caches(force=True)
        after = self.assert_reloaded(before, *before)
        bridge.refresh_engine_caches()
        self.assert_reloaded(after)

    def test_disk_card_edit_and_switched_root(self):
        before = self.cached()
        path = profiles.CARDS / 'anna.yaml'
        data = before['card'].model_dump(mode='json')
        data['identity']['name'] = '改名'
        path.write_text(json.dumps(data), encoding='utf-8')
        bridge.refresh_engine_caches()
        after = self.assert_reloaded(before, 'card', 'local')
        self.assertEqual(after['local'].identity.name, '改名')
        other = self.root / 'other'
        other.mkdir()
        os.link(path, other / path.name)
        bridge.refresh_engine_caches()
        original = profiles.load_card('anna')
        with patch.object(profiles, 'CARDS', other):
            bridge.refresh_engine_caches()
            self.assertIsNot(profiles.load_card('anna'), original)

    def test_card_indices_and_questionnaire_follow_add_and_delete(self):
        preset = profiles.load_card('tursom', preset=True).model_dump(mode='json')
        preset['id'] = 'extra'
        bridge.save_card('preset', 'extra', data=preset, create=True)
        self.assertIn('extra', bridge.story_creation_form('herbalist')['templates'])
        self.assertIs(bridge.engine_story.TEMPLATES, profiles.TEMPLATES)
        self.assertIs(bridge.creation.TEMPLATES, profiles.TEMPLATES)
        setting.local_card('fantasy', 'extra', preset=True)
        bridge.delete_card('preset', 'extra')
        self.assertNotIn('extra', bridge.story_creation_form('herbalist')['templates'])
        with self.assertRaises(ValueError):
            setting.local_card('fantasy', 'extra', preset=True)

        extra = profiles.CARDS / 'extra.yaml'
        extra.write_text(json.dumps(preset), encoding='utf-8')
        bridge.refresh_engine_caches()
        self.assertIn('extra', bridge.engine_story.ROLES)
        profiles.load_card('extra')
        extra.unlink()
        extra.symlink_to(profiles.CARDS / 'anna.yaml')
        bridge.refresh_engine_caches()
        self.assertNotIn('extra', bridge.engine_story.ROLES)
        with self.assertRaises(ValueError):
            profiles.load_card('extra')

    def test_deleted_preset_cannot_fall_back_to_same_named_character(self):
        story = setting.story('herbalist').model_dump(mode='json')
        data = profiles.load_card('tursom', preset=True).model_dump(mode='json')
        bridge.save_card('character', 'tursom', data=data, create=True)
        self.assertTrue(bridge.validate_story('herbalist', data=story)['valid'])
        (profiles.PRESETS / 'tursom.yaml').unlink()
        result = bridge.validate_story('herbalist', data=story)
        self.assertFalse(result['valid'])
        self.assertIn('presets/', result['errors'][0])
        with self.assertRaises(ValueError):
            bridge.story_creation_form('herbalist')

    def test_world_override_and_uncached_scenes(self):
        before = self.cached()
        data = before['world'].model_dump(mode='json')
        data['overrides']['anna']['identity']['name'] = '新店主'
        bridge.save_world_file('fantasy', 'world', data=data)
        after = self.assert_reloaded(before, 'world', 'local')
        self.assertEqual(after['local'].identity.name, '新店主')
        bridge.save_world_file('fantasy', 'scenes', data={'scenes': {'porch': {'name': '新门廊'}}})
        self.assert_reloaded(after)
        state = bridge.engine_state.initial(story_id='herbalist')
        self.assertEqual(state['world']['location'], '新门廊')

    def test_lore_edit_and_removal_revalidate_story(self):
        before = self.cached()
        path = self.world / 'lorebook.json'
        path.write_text('{"entries": {}}', encoding='utf-8')
        bridge.refresh_engine_caches()
        after = self.assert_reloaded(before, 'lore', 'story')
        self.assertEqual(after['lore'], [])
        path.unlink()
        bridge.refresh_engine_caches()
        with self.assertRaises(FileNotFoundError):
            setting.story('herbalist')
        bridge.save_world_file('fantasy', 'lorebook', data={'entries': {}})
        self.assertEqual(setting.story('herbalist').world, 'fantasy')

    def test_story_replacement_preserving_size_and_mtime(self):
        before = self.cached()
        story = before['story'].model_dump(mode='json')
        story['name'] = 'first'
        bridge.save_story('herbalist', data=story)
        after = self.assert_reloaded(before, 'story')
        self.assertEqual(after['story'].name, 'first')
        path = setting.STORIES / 'herbalist.yaml'
        info = path.stat()
        staged = path.with_suffix('.tmp')
        staged.write_bytes(path.read_bytes().replace(b'first', b'other'))
        os.utime(staged, ns=(info.st_atime_ns, info.st_mtime_ns))
        staged.replace(path)
        bridge.refresh_engine_caches()
        self.assertEqual(setting.story('herbalist').name, 'other')
        bridge.delete_story('herbalist')
        with self.assertRaises(ValueError):
            setting.story('herbalist')

    def test_rules_mismatch_repeatedly_blocks_requests_and_writes(self):
        raw = self.types.read_bytes()
        self.types.write_bytes(raw + b'\n# no semantic change\n')
        for force in (False, True, False):
            with self.assertRaisesRegex(ValueError, r'types\.yaml.*重启'):
                bridge.refresh_engine_caches(force=force)
        with self.assertRaisesRegex(ValueError, '重启'):
            bridge.delete_card('character', 'anna')
        self.assertTrue((profiles.CARDS / 'anna.yaml').is_file())
        self.types.unlink()
        with self.assertRaisesRegex(ValueError, r'types\.yaml.*重启'):
            bridge.refresh_engine_caches()
        self.types.write_bytes(raw)
        bridge.refresh_engine_caches()

    def test_failed_replace_leaves_original_and_cache_intact(self):
        before = self.cached()
        path = profiles.CARDS / 'anna.yaml'
        raw = path.read_bytes()
        names = set(profiles.CARDS.iterdir())
        data = before['card'].model_dump(mode='json')
        data['identity']['name'] = '新名字'
        with patch.object(Path, 'replace', side_effect=OSError('replace failed')):
            with self.assertRaisesRegex(OSError, 'replace failed'):
                bridge.save_card('character', 'anna', data=data)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(set(profiles.CARDS.iterdir()), names)
        bridge.refresh_engine_caches()
        self.assert_reloaded(before)


if __name__ == '__main__':
    unittest.main()
