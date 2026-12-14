"""Tests for admin/engine_bridge.py and admin/server.py."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

import yaml

ADMIN_DIR = Path(__file__).resolve().parent
ROOT = ADMIN_DIR.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))

import engine_bridge as bridge  # noqa: E402
import server  # noqa: E402


class AdminIsolatedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / 'saves').mkdir()
        for folder in ('characters', 'presets', 'worlds', 'stories'):
            src = ROOT / folder
            dst = self.base / folder
            if src.exists():
                shutil.copytree(src, dst)
            else:
                dst.mkdir(parents=True)

        self.patchers = [
            patch.object(bridge.profiles, 'CARDS', self.base / 'characters'),
            patch.object(bridge.profiles, 'PRESETS', self.base / 'presets'),
            patch.object(bridge.setting, 'WORLDS', self.base / 'worlds'),
            patch.object(bridge.setting, 'STORIES', self.base / 'stories'),
            patch.object(bridge.engine_story, 'SLOTS', self.base / 'saves'),
            patch.object(bridge.engine_story, 'ACTIVE', self.base / 'saves' / 'CURRENT'),
        ]
        for p in self.patchers:
            p.start()
        bridge.refresh_engine_caches()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        bridge.refresh_engine_caches()
        self.tmp.cleanup()

    def test_cards_crud_validate_and_tavern(self):
        chars = bridge.list_cards('character')
        self.assertTrue(any(c['id'] == 'anna' for c in chars))
        anna = next(c for c in chars if c['id'] == 'anna')
        self.assertTrue(anna['validation']['valid'])

        # Duplicate key check in raw mode
        dup_yaml = anna['raw'] + '\nid: anna\n'
        res = bridge.validate_card('character', 'anna', raw=dup_yaml)
        self.assertFalse(res['valid'])

        # Create a new player preset, update, export tavern, delete
        new_card = yaml.safe_load((self.base / 'presets' / 'tursom.yaml').read_text(encoding='utf-8'))
        new_card['id'] = 'guest_player'
        new_card['identity']['name'] = '测试旅人'
        created = bridge.save_card('preset', 'guest_player', data=new_card, create=True)
        self.assertEqual(created['id'], 'guest_player')
        tavern = bridge.export_tavern('preset', 'guest_player')
        self.assertEqual(tavern['spec'], 'chara_card_v2')
        self.assertEqual(tavern['data']['name'], '测试旅人')
        bridge.delete_card('preset', 'guest_player')
        self.assertFalse((self.base / 'presets' / 'guest_player.yaml').exists())

    def test_worlds_lorebook_and_scenes(self):
        worlds = bridge.list_worlds()
        self.assertTrue(any(w['id'] == 'fantasy' for w in worlds))

        # Create a new world and validate lorebook + scenes + simulator
        bridge.create_world('test_harbor', '测试港', '银币')
        lore_data = {
            'entries': {
                '0': {'order': 100, 'key': [], 'constant': True, 'disable': False, 'comment': '常驻', 'content': '海风。'},
                '1': {'order': 80, 'key': ['灯塔', '码头'], 'constant': False, 'disable': False, 'comment': '灯塔', 'content': '灯塔亮着。'},
            }
        }
        bridge.save_world_file('test_harbor', 'lorebook', data=lore_data)
        matches = bridge.simulate_lorebook('test_harbor', '夜晚走到码头边')
        self.assertEqual([m['comment'] for m in matches], ['常驻', '灯塔'])

        scenes_data = {
            'scenes': {'dock': {'name': '码头'}, 'lighthouse': {'name': '灯塔', 'parent': 'dock'}},
            'passages': {'bridge': {'a': 'dock', 'b': 'lighthouse', 'door': 'open'}},
        }
        bridge.save_world_file('test_harbor', 'scenes', data=scenes_data)
        invalid_scenes = bridge.validate_world_file(
            'test_harbor',
            'scenes',
            data={'scenes': {'a': {'name': 'A', 'parent': 'a'}}, 'passages': {}},
        )
        self.assertFalse(invalid_scenes['valid'])
        bridge.delete_world('test_harbor')

    def test_stories_validation_and_saves_branch_ops(self):
        # Verify existing invalid story config reports errors gracefully without crashing
        stories = bridge.list_stories()
        self.assertTrue(len(stories) >= 1)

        # Create a valid story config and exercise saves + branch tree + diff
        valid_story = {
            'name': '测试故事',
            'world': 'fantasy',
            'initial_control': 'traveler',
            'lead': 'keeper',
            'cast': {'traveler': 'tursom', 'keeper': 'anna'},
            'default_start': '初遇',
            'creation': {
                'name': {'field': 'identity.name', 'label': '名字', 'type': 'Text'},
            },
            'starts': {
                '初遇': {
                    'scene': 'porch',
                    'weather': '晴',
                    'clock': '10:00',
                    'characters': {'traveler': {'cash': 10, 'pose': '站着'}, 'keeper': {'cash': 20, 'pose': '看着'}},
                    'relationship': {'identity': '陌生人', 'affection': 0},
                    'recent': '初遇。',
                    'next': '待回应。',
                }
            },
        }
        bridge.save_story('test_story', data=valid_story, create=True)
        form = bridge.story_creation_form('test_story')
        self.assertEqual(form['questions'][0]['id'], 'name')

        detail = bridge.create_new_save('测试档', 'test_story', answers={'name': '小旅人'})
        self.assertEqual(detail['name'], '测试档')
        self.assertEqual(detail['active_branch'], 'main')

        switched_ctrl = bridge.control_save('测试档', 'keeper')
        self.assertEqual(switched_ctrl['head_detail']['snapshot']['controlled_id'], 'keeper')

        forked = bridge.fork_branch('测试档', '分支一', 0)
        self.assertEqual(forked['active_branch'], '分支一')
        tagged = bridge.tag_node('测试档', '起点标签', 0)
        self.assertEqual(tagged['tags'][0]['name'], '起点标签')
        checked = bridge.checkout_branch('测试档', 'main')
        self.assertEqual(checked['active_branch'], 'main')
        diff_res = bridge.diff_save_nodes('测试档', 0, 0)
        self.assertEqual(diff_res['diffs'], [])
        copied = bridge.copy_save('测试档', '副本档', 0)
        self.assertEqual(copied['name'], '副本档')

    def _create_branched_save(self):
        root = bridge.engine_state.initial(story_id='herbalist')
        head = bridge.engine_state.advance(root, {
            'input': '我等雨停。', 'narration': '雨声渐弱。' * 100, 'minutes': 5,
        })
        path = bridge.engine_story.slot('摘要测试')
        with bridge.slots_lock(), bridge.engine_story.database(path, 'rwc') as db, db:
            bridge.tree.schema(db)
            bridge.tree.start(db, root)
            node = bridge.tree.append(db, head, root)
            bridge.tree.mark(db, '雨停', node, branch=False)
            bridge.tree.mark(db, '支线', 0, branch=True)
            bridge.tree.append(db, bridge.engine_state.switch_control(root, 'keeper'), root)
            bridge.tree.checkout(db, 'main')
        return head

    def test_list_saves_reads_only_head_summary(self):
        head = self._create_branched_save()
        with (
            patch.object(bridge.tree, 'summary', wraps=bridge.tree.summary) as summary,
            patch.object(bridge.tree, 'summaries') as summaries,
            patch.object(bridge.tree, 'iter_nodes', create=True) as iter_nodes,
            patch.object(bridge.tree, 'load') as load,
        ):
            item, = bridge.list_saves()['saves']
        self.assertIsNone(item['error'])
        summary.assert_called_once()
        self.assertEqual(summary.call_args.args[1], 1)
        summaries.assert_not_called()
        iter_nodes.assert_not_called()
        load.assert_not_called()
        self.assertEqual((item['user_version'], item['head_node'], item['step']), (2, 1, 1))
        self.assertEqual((item['node_count'], item['branch_count']), (3, 2))
        self.assertEqual(item['time_label'], bridge.engine_story.time_label(head))
        self.assertEqual(item['location'], head['world']['location'])

    def test_save_detail_loads_only_full_head(self):
        head = self._create_branched_save()
        with (
            patch.object(bridge.tree, 'summaries', wraps=bridge.tree.summaries) as summaries,
            patch.object(bridge.tree, 'iter_nodes', create=True) as iter_nodes,
            patch.object(bridge.tree, 'load', wraps=bridge.tree.load) as load,
        ):
            detail = bridge.get_save_detail('摘要测试')
        summaries.assert_called_once()
        iter_nodes.assert_not_called()
        load.assert_called_once()
        self.assertEqual(load.call_args.args[1], 1)
        nodes = detail['nodes']
        self.assertEqual([(n['id'], n['parent_id'], n['is_head']) for n in nodes],
                         [(0, None, False), (1, 0, True), (2, 0, False)])
        self.assertEqual(nodes[1]['branches'], ['main'])
        self.assertEqual(nodes[1]['tags'], ['雨停'])
        self.assertEqual(nodes[2]['branches'], ['支线'])
        self.assertEqual(nodes[1]['input'], head['turn']['input'])
        preview = nodes[1]['narration_preview']
        self.assertTrue(preview.startswith('雨声渐弱。'))
        self.assertLessEqual(len(preview), 120)
        self.assertEqual(detail['head_detail']['snapshot'], head)
        self.assertEqual(bridge.get_save_node('摘要测试', 2)['snapshot']['controlled_id'], 'keeper')

    def test_saves_list_handles_corrupted_or_legacy(self):
        # Create an unsupported database version
        legacy = self.base / 'saves' / 'legacy_test.sqlite'
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute('CREATE TABLE steps (step INTEGER PRIMARY KEY, snapshot TEXT NOT NULL)')
            db.execute('INSERT INTO steps VALUES (0, ?)', ('{"step": 0}',))
            db.execute('PRAGMA user_version=1')
        res = bridge.list_saves()
        item = next(s for s in res['saves'] if s['name'] == 'legacy_test')
        self.assertIsNotNone(item['error'])


class AdminLiveHttpSmokeTest(unittest.TestCase):
    def test_http_server_serves_dist_and_api(self):
        import uvicorn

        config = uvicorn.Config(server.app, host='127.0.0.1', port=18765, log_level='warning')
        srv = uvicorn.Server(config)
        thread = threading.Thread(target=srv.run, daemon=True)
        thread.start()
        try:
            # Wait briefly for server startup
            for _ in range(30):
                try:
                    with urllib.request.urlopen('http://127.0.0.1:18765/api/overview', timeout=1) as resp:
                        self.assertEqual(resp.status, 200)
                        overview = json.loads(resp.read().decode('utf-8'))
                        self.assertIn('counts', overview)
                        break
                except Exception:
                    import time
                    time.sleep(0.1)
            else:
                self.fail('Uvicorn server did not respond in time')

            with urllib.request.urlopen('http://127.0.0.1:18765/', timeout=2) as html_resp:
                self.assertEqual(html_resp.status, 200)
                html = html_resp.read().decode('utf-8')
                self.assertIn('多世界故事档案管理台', html)

            for path in ('/api/cards?kind=character', '/api/cards?kind=preset', '/api/worlds', '/api/stories', '/api/saves'):
                with urllib.request.urlopen(f'http://127.0.0.1:18765{path}', timeout=2) as r:
                    self.assertEqual(r.status, 200)
        finally:
            srv.should_exit = True
            thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
