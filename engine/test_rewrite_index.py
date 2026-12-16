"""Rewrite windows and atomic publication on fresh native timelines."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

import blocks
import composition
import projection
import rewrite_index
from test_solo import install_eye_rewrites
import state
from native_db import temporary
import timeline as tree
from test_blocks import turn
from test_composition import command
from worldgraph import EDGE_LIMIT


def link(a, b, **options):
    return {'type': 'graph.Link', 'source': 'node:' + a, 'target': 'node:' + b, **options}


class RewriteIndexTest(unittest.TestCase):
    def database(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        return db

    def setUp(self):
        examples = Path(__file__).resolve().parents[1] / 'examples'
        install_eye_rewrites(self, examples)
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
            self.db.begin(write=True)
            if local:
                with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected global read')):
                    node = tree.play(self.db, draft)
            else:
                node = tree.play(self.db, draft)
        self.data = expected
        return self.verify(self.db, node, expected)

    def assert_rejected(self, view, draft, message):
        info = self.db.info()
        nodes = list(tree.nodes(self.db))
        head = tree.active(self.db)[1]
        for attempt in (view.preview, lambda request: tree.play(self.db, request)):
            with self.assertRaisesRegex(ValueError, message):
                attempt(draft)
            self.assertEqual(self.db.info(), info)
            self.assertEqual(list(tree.nodes(self.db)), nodes)
            self.assertEqual(tree.reader(self.db, head).root, view.root)
            self.assertEqual(tree.load(self.db, head), self.data)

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
        # Compare logical lookups against enumeration of the same node's graph and items.
        with patch.object(complete, 'get', wraps=complete.get) as reads:
            for prefix in ('graph/', 'items/'):
                list(complete.items(prefix))
            full_reads = reads.call_count
        before = self.db.info()
        with self.db:
            self.db.begin()
            with patch.object(view, 'get', wraps=view.get) as reads, \
                    patch.object(view, 'full', side_effect=AssertionError('parts loaded snapshot')), \
                    patch.object(view, 'window', side_effect=AssertionError('parts loaded window')):
                rows = view.parts('character:anna')
                self.assertEqual(rows, composition.parts(full, 'character:anna'))
                rows[0]['path'].clear()
                self.assertEqual(view.parts('character:anna'), composition.parts(full, 'character:anna'))
                self.assertLess(reads.call_count, 200)
            window = tree.reader(self.db, 0)
            with patch.object(window, 'get', wraps=window.get) as reads, \
                    patch.object(window, 'full', side_effect=AssertionError('unexpected global read')):
                local = window.window(context=True)
                self.assertLess(reads.call_count * 5, full_reads)
            self.assertNotIn('remote', local['scenes'])
            self.assertNotIn('n0', local['graph']['nodes'])
            self.assertNotIn('e0', local['graph']['edges'])
            self.assertEqual(local['generations'], full['generations'])
            for who in local['characters']:
                self.assertEqual(projection.panel(local, observer=who), projection.panel(full, observer=who))
            preview = view.preview(self.apply)
            self.assertEqual(preview['turn'], state.advance(full, self.apply, count_turn=False)['turn'])
        self.assertEqual(self.db.info(), before)
        self.assertEqual(list(tree.nodes(self.db)), [(0, None, 0)])
        expected = state.advance(full, self.apply)
        with patch.object(self.db, 'read', side_effect=AssertionError('extra snapshot read')), \
                patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected global projection')):
            node = tree.play(self.db, self.apply)
        writer = tree.reader(self.db, node)
        with patch.object(writer, 'get', wraps=writer.get) as reads, \
                patch.object(writer, 'full', side_effect=AssertionError('unexpected global read')):
            self.assertEqual(writer.window()['turn'], preview['turn'])
            self.assertLess(reads.call_count * 5, full_reads)
        self.assertEqual(writer.full(), expected)
        self.assertEqual(writer.hot, blocks.View(expected, self.db._call('read', node=node, section='private')).hot)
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
        self.play(self.apply)
        self.assertEqual(first.get('graph/edges/supply')['properties']['amount'], 100000)

        # A new transfer edge would exceed the actual native limit.
        self.db = self.database()
        self.data = second.full()
        edges = self.data['graph']['edges']
        edges.update({f'extra{i}': link('batch', 'other') for i in range(EDGE_LIMIT - len(edges))})
        capped = self.start()
        self.assertEqual(capped.get(rewrite_index.COUNTS)[1], EDGE_LIMIT)
        self.assert_rejected(capped, self.apply, '关系数量超限')
        self.assertEqual(second.get('graph/edges/supply')['properties']['amount'], 3000)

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
        self.assert_rejected(view, draft, '强引用')
        self.play(turn(graph={'edges': {'track': None, 'parallel': link('other', 'batch')}}), local=False)
        self.play(draft)

    def test_capacity_other_batches_and_generated_id_collision(self):
        self.graph['edges']['extra'] = {'type': 'story.Retained', 'source': 'node:eye_a',
                                        'target': 'node:other', 'properties': {'amount': 1001}}
        view = self.start()
        self.assert_rejected(view, self.apply, '容量')
        del self.data['graph']['edges']['extra']
        trial = state.advance(self.data, self.apply)
        generated, = trial['graph']['edges'].keys() - self.data['graph']['edges'].keys()
        self.data['graph']['edges'][generated] = link('other', 'batch')
        self.db = self.database()
        view = self.start()
        self.assert_rejected(view, self.apply, '冲突')
        self.verify(self.db, 0, self.data)

    def test_match_requires_all_parallel_edges(self):
        self.graph['nodes']['unrelated'] = {'type': 'story.Batch'}
        self.graph['edges']['off_path'] = link('batch', 'unrelated')
        self.data['rewrites']['transforms']['story.Match'] = {
            'roles': {'a': 'story.Batch', 'b': 'story.Batch'}, 'effects': [], 'record': {'type': 'story.Matched'},
            'require': [{'edge': {'source': 'a', 'target': 'b', 'type': 'graph.Link'}}]}
        draft = turn(actions=[{'id': 'match', 'type': 'story.Match', 'roles': {'a': 'node:batch', 'b': 'node:other'}}])
        view = self.start()
        preview = blocks.View(view.preview(draft), self.db._call('read', node=0, section='private'))
        self.assertNotIn('off_path', preview.window()['graph']['edges'])
        self.play(draft)
        ambiguous = self.play(turn(graph={'edges': {'again': link('batch', 'other')}}), local=False)
        self.assert_rejected(ambiguous, draft, '唯一匹配')

    def test_constraints_force_full_validation(self):
        self.data['rewrites']['constraints']['story.Links'] = {'relations': ['graph.Link'], 'acyclic': True}
        view = self.start()
        self.assert_rejected(view, turn(graph={'edges': {'back': link('other', 'batch')}}), '环')
        with patch.object(view, 'full', wraps=view.full) as full:
            self.assertEqual(view.window(), self.data)
            view.preview(self.apply)
            self.assertEqual(full.call_count, 2)
        self.play(self.apply, local=False)
