"""CAS rewrite windows, exclusively on fresh in-memory timelines."""

import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import blocks
import composition
import projection
import rewrite_index
import setting
import state
import timeline as tree
from test_blocks import turn
from test_composition import command


def link(a, b, **options):
    return {'type': 'graph.Link', 'source': 'node:' + a, 'target': 'node:' + b, **options}


class RewriteIndexTest(unittest.TestCase):
    def database(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        tree.schema(db)
        return db

    def setUp(self):
        examples = Path(__file__).resolve().parents[1] / 'examples'
        self.enterContext(patch.object(setting, 'STORIES', examples))
        setting.story.cache_clear()
        self.addCleanup(setting.story.cache_clear)
        self.db = self.database()
        self.data = state.initial(story_id='eye-rewrites')
        self.apply = json.loads((examples / 'apply-drops.json').read_text())
        library = self.data['rewrites']
        library['projections'] = {}  # Ordinary, non-simulation timeline.
        library['quantities']['story.MilliDrop'] = {
            'dimension': 'story.Volume', 'base_unit': 'tick', 'units': {'drop': 1000}}
        self.graph = self.data['graph']
        self.graph['edge_types']['graph.Link'] = {'source': 'story.Batch', 'target': 'story.Batch', 'unique': False}
        self.graph['nodes']['other'] = {'type': 'story.Batch'}
        self.graph['edges']['parallel'] = link('batch', 'other')

    def start(self):
        self.data = state.normalize(self.data)
        with self.db:
            tree.start(self.db, self.data)
        return tree.reader(self.db, 0)

    def verify(self, db, node, expected):
        view = tree.reader(db, node)
        self.assertEqual(view.full(), expected)
        self.assertEqual(dict(view.items(rewrite_index.PREFIX)), dict(rewrite_index.indexes(expected)))
        self.assertEqual(view.parts('character:anna'), composition.parts(expected, 'character:anna'))
        return view

    def play(self, draft, *, local=True):
        expected = state.advance(self.data, draft)
        with self.db:
            if local:
                with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected global read')):
                    node = tree.play(self.db, draft)
            else:
                node = tree.play(self.db, draft)
        self.data = expected
        return self.verify(self.db, node, expected)

    def background(self, count):
        self.data['scenes']['remote'] = {**self.data['scenes']['cafe'], 'name': '远方'}
        for i in range(count):
            self.graph['nodes'][f'n{i}'] = {'type': 'story.Batch'}
            self.graph['edges'][f'e{i}'] = link(f'n{i}', 'other')
            self.data['items'][f'box_{i}'] = {'name': '盒子', 'location': {'scene': 'remote', 'relation': 'at'}}

    def test_read_bounds_and_local_commit(self):
        self.background(600)
        self.graph['node_types']['graph.Sign'] = {'fields': {'label': {
            'type': 'core.Text', 'label': '标志', 'audience': 'public', 'importance': 'normal'}}}
        self.graph['nodes']['sign'] = {'type': 'graph.Sign', 'properties': {'label': '全局'}}
        view = self.start()
        complete = tree.reader(self.db, 0)
        full = complete.full()
        writes = self.db.total_changes
        self.db.execute('PRAGMA query_only=ON')
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected global read')), \
                patch.object(blocks.View, '_graph', side_effect=AssertionError('full graph scan')):
            with patch.object(view, '_empty', side_effect=AssertionError('parts loaded snapshot')):
                rows = view.parts('character:anna')
                self.assertEqual(rows, composition.parts(full, 'character:anna'))
                rows[0]['path'].clear()
                self.assertEqual(view.parts('character:anna'), composition.parts(full, 'character:anna'))
                self.assertLess(view.store.reads, 200)
            window = tree.reader(self.db, 0)
            local = window.window(context=True)
            self.assertNotIn('remote', local['scenes'])
            self.assertNotIn('n0', local['graph']['nodes'])
            self.assertNotIn('e0', local['graph']['edges'])
            self.assertEqual(local['generations'], full['generations'])
            for who in local['characters']:
                self.assertEqual(projection.panel(local, observer=who), projection.panel(full, observer=who))
            self.assertLess(window.store.reads * 5, complete.store.reads)
            preview = view.preview(self.apply)
            self.assertEqual(preview['turn'], state.advance(full, self.apply, count_turn=False)['turn'])
        self.assertEqual(self.db.total_changes, writes)
        self.db.execute('PRAGMA query_only=OFF')
        writer = tree.reader(self.db, 0)
        with patch.object(blocks.View, '_graph', side_effect=AssertionError('full graph scan')):
            hot = writer.commit(self.apply)
        self.assertIsNotNone(hot)
        self.assertLess(writer.store.reads * 5, complete.store.reads)
        expected = state.advance(full, self.apply)
        self.assertEqual(blocks.View(self.db, hot).full(), expected)
        self.assertEqual(hot, complete.update(full, expected))
        self.assertEqual(view.full(), full)

    def test_balance_removal_timer_branch_replay_and_copy(self):
        self.graph['edges']['supply']['properties']['amount'] = 2000
        original = self.start()
        first = self.play(self.apply)
        before_timer = self.data
        supply = '@rewrite/balance/story.Drops/item:bottle/node:batch'
        self.assertEqual(original.get(supply), 'supply')
        self.assertIsNone(first.get(supply))
        self.assertIsNone(first.get('@rewrite/in/node:batch/story.Bottled/item:bottle/supply'))
        self.assertIsNone(first.get('@rewrite/edges/story.Bottled/supply'))
        self.assertIsNone(first.get('graph/edges/supply'))
        self.assertEqual(first.hot['generations']['edge:supply'], 1)
        second = self.play(turn(10))
        settled = self.data
        sink = '@rewrite/balance/story.Drops/node:sink/node:batch'
        self.assertTrue(second.get(sink))
        self.assertIsNone(first.get(sink))
        tree.mark(self.db, 'alternative', 1, branch=True)
        self.data = before_timer
        swapped = self.play(turn(actions=[command('Swap', {'a': 'node:eye_a', 'b': 'node:eye_b'})],
                                 timers={'later': None}))
        slot = '@rewrite/slot/character:anna/left_eye'
        self.assertEqual(swapped.get(slot), 'right_mount')
        self.assertEqual(second.get(slot), 'left_mount')
        self.assertIsNone(swapped.get(sink))
        self.verify(self.db, 1, before_timer)
        self.verify(self.db, 2, settled)
        other = self.database()
        tree.export(self.db, other, 2)
        self.assertEqual(tree.active(other), ('main', 2, 0))
        self.verify(other, 1, before_timer)
        self.verify(other, 2, settled)
        self.assertEqual([row[0] for row in tree.iter_nodes(other)], [0, 1, 2])
        self.assertEqual(tree.active(self.db)[:2], ('alternative', 3))

    def test_same_ids_independent_slots_and_local_limit(self):
        first = self.start()
        self.db = self.database()
        self.data['graph']['edges']['supply']['properties']['amount'] = 3000
        second = self.start()
        self.assertNotEqual(first.root, second.root)
        self.assertEqual(second.get('graph/edges/supply')['properties']['amount'], 3000)
        self.assertEqual(first.get('graph/edges/supply')['properties']['amount'], 100000)
        writes = self.db.total_changes
        # Exercise the capacity gate without constructing 8192 edges.
        with patch.object(rewrite_index, 'EDGE_LIMIT', len(self.data['graph']['edges'])):
            self.assertIsNone(second.commit(self.apply))
        self.assertEqual(self.db.total_changes, writes)
        self.play(self.apply)
        self.assertEqual(first.get('graph/edges/supply')['properties']['amount'], 100000)

    def test_subtree_move_cascade_and_reuse(self):
        self.data['definitions']['nodes']['story.Eye']['slots'] = {
            'inner': {'label': '内层', 'accepts': ['story.Eye']}}
        del self.data['rewrites']['ledgers']['story.Drops']['accounts']['node:eye_b']
        self.graph['edge_types']['graph.Track'] = {'source': 'story.Batch', 'target': 'story.Eye'}
        self.graph['edges']['track'] = {'type': 'graph.Track', 'source': 'node:other', 'target': 'node:eye_b'}
        old = self.start()
        for ref in ('item:bottle', 'node:missing', 'character:missing'):
            with self.assertRaisesRegex(ValueError, '无效组合父实体'):
                old.parts(ref)
        move = command('Move', {'part': 'node:eye_b', 'parent': 'node:eye_a'}, slot='inner')
        moved = self.play(turn(actions=[move]))
        self.assertEqual(moved.parts('node:eye_a'), composition.parts(self.data, 'node:eye_a'))
        self.assertEqual(moved.parts('node:eye_a')[0]['path'], ['inner'])
        self.assertEqual(moved.parts('node:eye_b'), [])
        self.assertEqual(old.parts('node:eye_a'), [])
        self.assertIsNone(moved.get('@rewrite/out/character:anna/composition.HasPart/node:eye_b/right_mount'))
        self.assertEqual(moved.get('@rewrite/out/node:eye_a/composition.HasPart/node:eye_b/right_mount'), 'right_mount')
        removed = self.play(turn(actions=[command('Delete', {'part': 'node:eye_b'})]))
        for path in ('parent/node:eye_b', 'slot/node:eye_a/inner', 'nodes/story.Eye/eye_b',
                     'edges/graph.Track/track', 'out/node:other/graph.Track/node:eye_b/track',
                     'in/node:eye_b/graph.Track/node:other/track'):
            self.assertIsNone(removed.get('@rewrite/' + path))
        self.assertEqual(removed.window()['generations']['node:eye_b'], 1)
        attach = command('Attach', {'part': 'node:eye_b', 'parent': 'character:anna'}, slot='right_eye',
                         type='story.Eye', properties={'strain': 5}, edge='right_mount')
        new = self.play(turn(actions=[attach]))
        self.assertEqual(new.hot['generations']['node:eye_b'], 2)
        self.assertEqual(new.hot['generations']['edge:right_mount'], 3)
        self.assertEqual(new.parts('character:anna'), old.parts('character:anna'))

    def test_strong_reference_and_full_update(self):
        del self.data['rewrites']['ledgers']['story.Drops']['accounts']['node:eye_b']
        self.graph['edge_types']['graph.Track'] = {'source': 'story.Batch', 'target': 'story.Eye'}
        self.graph['edges']['track'] = {'type': 'graph.Track', 'source': 'node:other',
                                        'target': 'node:eye_b', 'strength': 'strong'}
        view = self.start()
        draft = turn(actions=[command('Delete', {'part': 'node:eye_b'})])
        writes = self.db.total_changes
        self.assertIsNone(view.commit(draft))
        with self.assertRaisesRegex(ValueError, '强引用'):
            tree.play(self.db, draft)
        self.assertEqual(writes, self.db.total_changes)
        self.play(turn(graph={'edges': {'track': None, 'parallel': link('other', 'batch')}}), local=False)
        self.play(draft)

    def test_capacity_other_batches_and_generated_id_collision(self):
        self.graph['edges']['extra'] = {'type': 'story.Retained', 'source': 'node:eye_a',
                                        'target': 'node:other', 'properties': {'amount': 1001}}
        view = self.start()
        self.assertIsNone(view.commit(self.apply))
        with self.assertRaisesRegex(ValueError, '容量'):
            view.preview(self.apply)
        del self.data['graph']['edges']['extra']
        trial = state.advance(self.data, self.apply)
        generated, = trial['graph']['edges'].keys() - self.data['graph']['edges'].keys()
        self.data['graph']['edges'][generated] = link('other', 'batch')
        self.db = self.database()
        view = self.start()
        writes = self.db.total_changes
        self.assertIsNone(view.commit(self.apply))
        for attempt in (view.preview, lambda draft: tree.play(self.db, draft)):
            with self.assertRaisesRegex(ValueError, '冲突'):
                attempt(self.apply)
        self.assertEqual(writes, self.db.total_changes)
        self.verify(self.db, 0, self.data)

    def test_match_requires_all_parallel_edges(self):
        self.graph['nodes']['unrelated'] = {'type': 'story.Batch'}
        self.graph['edges']['off_path'] = link('batch', 'unrelated')
        self.data['rewrites']['transforms']['story.Match'] = {
            'roles': {'a': 'story.Batch', 'b': 'story.Batch'}, 'effects': [], 'record': {'type': 'story.Matched'},
            'require': [{'edge': {'source': 'a', 'target': 'b', 'type': 'graph.Link'}}]}
        draft = turn(actions=[{'id': 'match', 'type': 'story.Match', 'roles': {'a': 'node:batch', 'b': 'node:other'}}])
        view = self.start()
        self.assertNotIn('off_path', view.preview(draft)['graph']['edges'])
        self.play(draft)
        ambiguous = self.play(turn(graph={'edges': {'again': link('batch', 'other')}}), local=False)
        self.assertIsNone(ambiguous.commit(draft))
        with self.assertRaisesRegex(ValueError, '唯一匹配'):
            tree.play(self.db, draft)

    def test_constraints_force_full_validation(self):
        self.data['rewrites']['constraints']['story.Links'] = {'relations': ['graph.Link'], 'acyclic': True}
        view = self.start()
        self.assertIsNone(view.commit(self.apply))
        with patch.object(view, 'full', wraps=view.full) as full:
            self.assertEqual(view.window(), self.data)
            view.preview(self.apply)
            self.assertEqual(full.call_count, 2)
        self.play(self.apply, local=False)
