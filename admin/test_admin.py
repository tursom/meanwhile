"""Isolated tests for the Admin bridge. HTTP coverage lives in story_server."""

from pathlib import Path
import shutil
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ADMIN_DIR = Path(__file__).resolve().parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))

import engine_bridge as bridge  # noqa: E402
import resource_catalog  # noqa: E402
import resource_library  # noqa: E402


class PrivateAdminTestCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.content = shutil.copytree(ADMIN_DIR.parent / 'content', self.base / 'content')
        self.saves = self.base / 'saves'
        self.saves.mkdir()
        # Cleanup runs after the patches unwind, so no private catalog survives the test.
        self.addCleanup(bridge.refresh_engine_caches, force=True)
        self.enterContext(patch.object(resource_catalog, 'ROOT', self.content))
        self.enterContext(patch.object(resource_library, 'CONTENT', self.content))
        self.enterContext(patch.object(bridge.engine_story, 'SLOTS', self.saves))
        self.enterContext(patch.object(bridge.engine_story, 'ACTIVE', self.saves / 'CURRENT'))
        bridge.refresh_engine_caches(force=True)

    def source_resource(self, view, rid):
        package = rid.partition('.')[0]
        items = view['manifests'][package]['data']['resources']
        return next(item for item in items if item['id'] == rid)


class AdminIsolatedTest(PrivateAdminTestCase):
    def test_overview_stories_and_creation_form(self):
        view = resource_library.list_resources()
        self.assertTrue(view['validation']['valid'], view['validation'])
        overview = bridge.get_overview()
        self.assertIsNone(overview['active_slot'])
        self.assertEqual(overview['counts'], {key: len(view[key]) for key in ('packages', 'resources')})

        stories = {item['id']: item for item in bridge.list_stories()}
        source = view['resources']['fantasy.Story']['data']
        story = stories['herbalist']
        self.assertEqual(story['validation'], {'valid': True, 'errors': []})
        self.assertEqual(story['name'], source['name'])
        self.assertEqual(story['world'], 'fantasy')
        self.assertEqual(story['data']['cast'], source['cast'])
        form = bridge.story_creation_form('herbalist', start=story['default_start'])
        self.assertEqual(form['player'], 'shared.tursom')
        self.assertIn('shared.anna', form['templates'])
        self.assertNotIn('coast.civic', form['templates'])
        self.assertEqual(bridge.story_creation_form('herbalist', player='shared.anna')['player'], 'shared.anna')
        self.assertEqual({q['id'] for q in form['questions']}, set(form['controls']))
        self.assertEqual(form['controls']['age']['min'], 1)
        self.assertEqual(form['controls']['skills']['encoding'], 'array')
        self.assertNotIn('cash', form['controls'])
        self.assertIn('travel_note', form['generated'])

    def test_invalid_reference_rejected_before_package_write(self):
        view = resource_library.list_resources()
        story = self.source_resource(view, 'fantasy.Story')
        story['data']['world'] = 'fantasy.Missing'
        path = self.content / 'fantasy/package.yaml'
        original = path.read_bytes()
        for save in (False, True):
            with self.subTest(save=save), self.assertRaisesRegex(ValueError, 'fantasy.Missing'):
                resource_library.edit_package('fantasy', view['revision'], resource=story, save=save)
            self.assertEqual(path.read_bytes(), original)

    def test_invalid_questionnaire_is_reported_per_story(self):
        view = resource_library.list_resources()
        story = self.source_resource(view, 'fantasy.Story')
        story['data']['creation']['name']['field'] = 'components.story.Missing.name'
        resource_library.edit_package('fantasy', view['revision'], resource=story, save=True)
        validation = {item['id']: item['validation'] for item in bridge.list_stories()}
        self.assertFalse(validation['herbalist']['valid'])
        self.assertIn('components.story.Missing.name', validation['herbalist']['errors'][0])
        self.assertTrue(validation['tide']['valid'])
        with self.assertRaisesRegex(ValueError, 'components.story.Missing.name'):
            bridge.story_creation_form('herbalist')

    def test_invalid_save_requests_leave_no_slot(self):
        for name in ('', '..', '../outside', 'a/b', 'a\\b', 'name ', 'x' * 49):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, '存档名无效'):
                bridge.create_new_save(name, 'herbalist')
        for kwargs in ({'start': '不存在'}, {'player': 'coast.civic'}, {'answers': {'age': 0}},
                       {'answers': {'cash': 99}}, {'control': 'shared.anna'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                bridge.create_new_save('无效档', 'herbalist', **kwargs)
            self.assertEqual(bridge.list_saves(), {'active_slot': None, 'saves': []})

    def test_save_control_branch_tag_diff_and_undo(self):
        detail = bridge.create_new_save('测试档', 'herbalist', answers={'name': '小旅人'}, seed=42)
        self.assertTrue(detail['active'])
        self.assertEqual((detail['active_branch'], detail['head_node']), ('main', 0))
        snapshot = detail['head_detail']['snapshot']
        self.assertEqual(snapshot['schema_version'], 14)
        self.assertEqual(snapshot['generations']['character:traveler'], 1)
        self.assertEqual(snapshot['characters']['traveler']['profile']['identity']['name'], '小旅人')
        self.assertEqual(snapshot['resources']['seed'], 42)
        catalog = snapshot['resources']['catalog']
        source = resource_library.list_resources()['manifests']['fantasy']['data']
        self.assertEqual(catalog['packages']['fantasy']['package_id'], source['package_id'])
        story = next(item for item in source['resources'] if item['id'] == 'fantasy.Story')
        for field in ('resource_id', 'resource_version'):
            self.assertEqual(catalog['resources']['fantasy.Story'][field], story[field])

        switched = bridge.control_save('测试档', 'keeper')
        self.assertEqual(switched['head_detail']['snapshot']['controlled_id'], 'keeper')
        self.assertEqual(bridge.diff_save_nodes('测试档', 0, 0)['diffs'], [])
        self.assertIn('controlled_id: traveler → keeper', bridge.diff_save_nodes('测试档', 0, 1)['diffs'])
        forked = bridge.fork_branch('测试档', '分支一', 0)
        self.assertEqual((forked['active_branch'], forked['head_node']), ('分支一', 0))
        self.assertEqual(forked['head_detail']['snapshot'], snapshot)
        tagged = bridge.tag_node('测试档', '起点标签', 0)
        self.assertEqual(tagged['tags'], [{'name': '起点标签', 'node': 0, 'step': 0}])
        checked = bridge.checkout_branch('测试档', 'main')
        self.assertEqual((checked['active_branch'], checked['head_node']), ('main', 1))
        self.assertEqual(bridge.undo_save('测试档')['head_node'], 0)
        self.assertEqual(bridge.get_save_node('测试档', 1)['snapshot']['controlled_id'], 'keeper')

    def test_copy_switch_and_delete(self):
        original = bridge.create_new_save('原档', 'herbalist', control='keeper')
        self.assertEqual(original['head_detail']['snapshot']['controlled_id'], 'keeper')
        bridge.control_save('原档', 'traveler')
        copied = bridge.copy_save('原档', '副本档', 0)
        self.assertFalse(copied['active'])
        self.assertEqual(len(copied['nodes']), 1)
        self.assertEqual(copied['head_detail']['snapshot'], original['head_detail']['snapshot'])
        self.assertEqual(bridge.get_overview()['active_slot'], '原档')
        self.assertEqual(bridge.switch_save('副本档'), {'active_slot': '副本档'})
        remaining = bridge.delete_save('原档')
        self.assertEqual(remaining['active_slot'], '副本档')
        self.assertEqual([item['name'] for item in remaining['saves']], ['副本档'])
        self.assertEqual(bridge.delete_save('副本档'), {'active_slot': None, 'saves': []})

    def test_unlocated_actor_and_component_reflection(self):
        detail = bridge.create_new_save('潮汐', 'tide', switch_to=False)
        self.assertFalse(detail['active'])
        self.assertIsNone(detail['nodes'][0]['location'])
        self.assertIsNone(bridge.list_saves()['saves'][0]['location'])
        head = detail['head_detail']
        self.assertIsNone(head['perceptions']['city']['scene'])
        self.assertEqual(head['snapshot']['components']['character:city']['world.Grid']['reserve'], 72)
        entries = head['types']['entries']
        self.assertEqual(entries['world.Grid']['kind'], 'component')
        self.assertIn('world.reserve', entries['world.Grid']['dependencies'])
        self.assertIn('world.Grid', entries['world.reserve']['usages'])
        self.assertIn('numeric', entries['core.Integer']['capabilities'])

    def _create_branched_save(self):
        root = bridge.engine_state.initial(story_id='herbalist')
        turn = {
            'input': '我等雨停。', 'narration': '雨声渐弱。' * 100, 'minutes': 5,
            'definitions': {'types': {'local.Rain': {'base': 'core.Integer', 'min': 0}}},
        }
        path = bridge.engine_story.slot('摘要测试')
        with bridge.slots_lock(), bridge.engine_story.database(path, 'rwc') as db, db:
            bridge.tree.schema(db)
            bridge.tree.start(db, root)
            node = bridge.tree.play(db, turn)
            head = bridge.tree.load(db, node)
            for key in ('input', 'narration', 'minutes'):
                self.assertEqual(head['turn'][key], turn[key])
            bridge.tree.mark(db, '雨停', node, branch=False)
            bridge.tree.mark(db, '支线', 0, branch=True)
            db.control('keeper', branch='支线', expected=db.info()['branches']['支线'], request_id='control')
            bridge.tree.checkout(db, 'main')
        return head

    def test_node_reflection_is_historical_and_branch_local(self):
        self._create_branched_save()
        name = '摘要测试'
        current = bridge.get_save_detail(name)['head_detail']['types']
        self.assertEqual(current, bridge.get_save_node(name, 1)['types'])
        self.assertEqual(current['entries']['local.Rain']['dependencies'], ['core.Integer'])
        self.assertIn('local.Rain', current['entries']['core.Integer']['usages'])
        for node in (0, 2):
            previous = bridge.get_save_node(name, node)['types']
            self.assertNotEqual(previous['digest'], current['digest'])
            self.assertNotIn('local.Rain', previous['entries'])
            self.assertNotIn('local.Rain', previous['entries']['core.Integer']['usages'])
        self.assertEqual(bridge.get_save_detail(name)['head_node'], 1)

    def test_list_saves_reads_only_head_summary(self):
        head = self._create_branched_save()
        with (
            patch.object(bridge.tree, 'summary', wraps=bridge.tree.summary) as summary,
            patch.object(bridge.tree, 'node_count', wraps=bridge.tree.node_count) as count,
            patch.object(bridge.tree, 'nodes') as nodes,
            patch.object(bridge.tree, 'summaries') as summaries,
            patch.object(bridge.tree, 'iter_nodes') as iter_nodes,
            patch.object(bridge.tree, 'load') as load,
        ):
            item, = bridge.list_saves()['saves']
        self.assertIsNone(item['error'])
        summary.assert_called_once()
        self.assertEqual(summary.call_args.args[1], 1)
        count.assert_called_once()
        nodes.assert_not_called()
        summaries.assert_not_called()
        iter_nodes.assert_not_called()
        load.assert_not_called()
        self.assertEqual(bridge.tree.DB_VERSION, 1)
        self.assertEqual((item['user_version'], item['head_node'], item['step']), (bridge.tree.DB_VERSION, 1, 1))
        self.assertEqual((item['node_count'], item['branch_count']), (3, 2))
        self.assertEqual(item['time_label'], bridge.engine_story.time_label(head))
        self.assertEqual(item['location'], head['world']['location'])

    def test_save_detail_loads_only_full_head(self):
        head = self._create_branched_save()
        with (
            patch.object(bridge.tree, 'node_page', wraps=bridge.tree.node_page) as page,
            patch.object(bridge.tree, 'summaries') as summaries,
            patch.object(bridge.tree, 'iter_nodes') as iter_nodes,
            patch.object(bridge.tree, 'reader', wraps=bridge.tree.reader) as load,
        ):
            detail = bridge.get_save_detail('摘要测试')
        page.assert_called_once()
        summaries.assert_not_called()
        self.assertEqual(detail['node_count'], 3)
        self.assertIsNone(detail['next_cursor'])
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
        self.assertEqual(nodes[1]['narration_preview'], head['turn']['narration'][:120])
        self.assertEqual(detail['head_detail']['snapshot'], head)
        self.assertEqual(bridge.get_save_node('摘要测试', 2)['snapshot']['controlled_id'], 'keeper')

    def test_timeline_large_page_off_page_references_and_sparse_search(self):
        head = self._create_branched_save()
        # Keep real off-page references and head reads. Simulate 257 newer records.
        with bridge.engine_story.database(bridge.engine_story.slot('摘要测试')) as db:
            rows = list(bridge.tree.summaries(db))
        summary = dict(head, turn={'input': '继续', 'narration': '风起。'})
        rows.extend((i, i - 1, i, summary) for i in range(3, 260))
        rows.reverse()

        def page(db, *, limit, cursor, ancestor, reverse, summaries):
            self.assertEqual((ancestor, reverse, summaries), (None, True, True))
            start = 0 if cursor is None else int(cursor.removeprefix('位置.'))
            end = start + limit
            return rows[start:end], f'位置.{end}' if end < len(rows) else None

        with (
            patch.object(bridge.tree, 'node_page', side_effect=page, create=True) as read,
            patch.object(bridge.tree, 'node_count', return_value=len(rows), create=True),
            patch.object(bridge.tree, 'ancestors', wraps=bridge.tree.ancestors) as refs,
            patch.object(bridge.tree, 'summaries', side_effect=AssertionError('full scan')),
            patch.object(bridge.tree, 'nodes', side_effect=AssertionError('full scan')),
        ):
            detail = bridge.get_save_detail('摘要测试')
            self.assertEqual(detail['node_count'], 260)
            self.assertEqual([n['id'] for n in detail['nodes']], list(range(132, 260)))
            self.assertEqual(detail['head_detail']['snapshot'], head)
            self.assertEqual([(b['head'], b['step']) for b in detail['branches']], [(1, 1), (2, 1)])
            self.assertEqual(detail['tags'], [{'name': '雨停', 'node': 1, 'step': 1}])
            self.assertEqual(refs.call_count, 2)
            self.assertTrue(all(call.kwargs['limit'] == 1 for call in refs.call_args_list))
            with patch.object(bridge.tree, 'reader', side_effect=AssertionError('full snapshot')):
                older = bridge.get_save_timeline('摘要测试', cursor=detail['next_cursor'], limit=256)
                self.assertEqual([n['id'] for n in older['nodes']], list(range(131, -1, -1)))
                self.assertIsNone(older['next_cursor'])
                self.assertTrue(older['nodes'][-2]['is_head'])
                read.reset_mock()
                empty = bridge.get_save_timeline('摘要测试', q='雨声渐弱', limit=256)
                read.assert_called_once()
                self.assertEqual(read.call_args.kwargs['limit'], 256)
                self.assertEqual(empty['nodes'], [])
                self.assertIsInstance(empty['next_cursor'], str)
                last = bridge.get_save_timeline('摘要测试', q='雨声渐弱', cursor=empty['next_cursor'])
                self.assertEqual(last, dict(nodes=[older['nodes'][-2]], node_count=260, next_cursor=None))
                self.assertEqual([n['id'] for n in bridge.get_save_timeline('摘要测试', q='259')['nodes']], [259])

    def test_timeline_ancestor_and_summary_fields(self):
        self._create_branched_save()
        timeline = bridge.get_save_timeline
        name = '摘要测试'
        bridge.tag_node(name, '独有标签', 1)
        nodes = timeline(name)['nodes']
        self.assertEqual([n['id'] for n in nodes], [2, 1, 0])
        for query in ('我等雨', '渐弱', nodes[1]['location'], nodes[1]['time_label'], '独有标签', ' MAIN '):
            with self.subTest(query=query):
                self.assertTrue(query)
                self.assertIn(nodes[1], timeline(name, q=query)['nodes'])
        first = timeline(name, ancestor=2, limit=1)
        self.assertEqual(first['nodes'], nodes[:1])
        self.assertIsInstance(first['next_cursor'], str)
        second = timeline(name, ancestor=2, cursor=first['next_cursor'])
        self.assertEqual(second, dict(nodes=nodes[-1:], node_count=3, next_cursor=None))
        self.assertEqual(timeline(name, ancestor=0), second)
        self.assertEqual(timeline(name, ancestor=2, q='雨停')['nodes'], [])

    def test_list_rejects_other_versions_before_reading_heads(self):
        template = self.base / 'native.sqlite'
        with bridge.engine_story.database(template, 'rwc') as db, db:
            bridge.tree.schema(db)
            bridge.tree.start(db, bridge.engine_state.initial(story_id='herbalist'))
        # Change only the container header, keeping a valid native head behind it.
        image = bytearray(template.read_bytes())
        self.assertEqual(struct.unpack_from('>I4xI', image, 60), (1, 0x4D574C44))
        versions = (0, *range(2, 14))
        for version in versions:
            struct.pack_into('>I', image, 60, version)
            (self.saves / f'v{version}.sqlite').write_bytes(image)
        struct.pack_into('>I4xI', image, 60, 1, 0)
        (self.saves / 'foreign.sqlite').write_bytes(image)
        with patch.object(bridge.tree, 'active') as active:
            items = bridge.list_saves()['saves']
        active.assert_not_called()
        self.assertCountEqual([item['user_version'] for item in items], (*versions, 1))
        for item in items:
            self.assertIn('不支持的数据库格式', item['error'])
            self.assertNotIn('head_node', item)


if __name__ == '__main__':
    unittest.main()
