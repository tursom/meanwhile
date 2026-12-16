import unittest

from jsonschema import Draft202012Validator

import scenes
import timeline as tree
from contracts import default_rules
from native_db import temporary
from state import advance, initial, switch_control
from test_worldgraph import magic
from worldgraph import WorldGraph


def turn(minutes=0, **kwargs):
    return {'input': '观察', 'narration': '桌角有半杯红茶。', 'minutes': minutes, **kwargs}


TTL = {'policy': 'temporary', 'turns': 1}
IDLE = {'policy': 'idle', 'turns': 2, 'minutes': 20}
DETAIL = {'scene': 'street', 'key': 'tea', 'text': '半杯凉茶'}


def tea(life=TTL, **fields):
    return {'name': '茶', 'lifecycle': life, **fields}


class LifetimeTest(unittest.TestCase):
    def setUp(self):
        self.start = initial(seed=1)

    def test_lazy_detail_and_scope(self):
        saved = advance(self.start, turn(changes={'scenes': {'street': {'details': {'tea': '凉茶'}}}}))
        self.assertEqual(saved['graph'], self.start['graph'])
        self.assertEqual(scenes.view(saved, 'anna')['details'], {'tea': '凉茶'})
        draft = turn(routes={'anna': ['cafe']}, changes={
            'scenes': {'street': {'details': {'tea': None}}},
            'items': {'tea': tea({'policy': 'scoped', 'scope': 'picnic', 'action': 'demote', 'detail': DETAIL})}})
        Draft202012Validator(default_rules().schema('turn')).validate(draft)
        saved = advance(saved, draft)
        Draft202012Validator(default_rules().schema('snapshot')).validate(saved)
        self.assertEqual(saved['scenes']['street']['details'], {})
        self.assertIn('tea', advance(saved, turn(999))['items'])
        result = advance(saved, turn(end_scopes=['picnic']))
        self.assertNotIn('tea', result['items'])
        self.assertEqual(scenes.view(result, 'tursom')['details'], {'tea': '半杯凉茶'})
        self.assertFalse(scenes.view(result, 'anna')['details'])
        self.assertFalse(result['tracking']['stamps'])

    def test_idle_clock_and_promotion(self):
        saved = advance(self.start, turn(500, changes={'items': {'tea': tea(IDLE)}}))
        held = switch_control(saved, 'anna')
        self.assertEqual(saved['tracking'], held['tracking'])
        step = advance(held, turn(19))
        self.assertNotIn('tea', advance(step, turn())['items'])
        self.assertNotIn('tea', advance(saved, turn(20))['items'])
        for draft in [turn(1, touch=['item:tea']), turn(1, changes={'items': {'tea': {'temperature': 42}}})]:
            refreshed = advance(step, draft)
            self.assertIn('tea', advance(refreshed, turn(19))['items'])
            self.assertNotIn('tea', advance(refreshed, turn(20))['items'])
        promoted = advance(step, turn(changes={'items': {'tea': {'lifecycle': {'policy': 'permanent'}}}}))
        self.assertIn('tea', advance(promoted, turn(500))['items'])
        self.assertFalse(promoted['tracking']['stamps'])

    def test_expiring_reference_and_touch_on_both_deadlines(self):
        items = {key: tea(dict(IDLE, policy=policy)) for key, policy in [('a', 'temporary'), ('b', 'idle')]}
        ref = {'type': 'core.ItemRef', 'label': '线索', 'value': 'a', 'remaining_minutes': 20}
        first = WorldGraph(self.start).commit(turn(changes={'items': items, 'world': {'extensions': {'clue': ref}}}))
        second = first.commit(turn(19))
        last = second.commit(turn(1, touch=['item:a', 'item:b']))
        self.assertNotIn('clue', last.snapshot['world']['extensions'])
        self.assertEqual(last.gc_report['removed']['item:a'], 'turns:delete')
        self.assertIn('b', last.snapshot['items'])
        self.assertEqual(last.commit(turn(20)).gc_report['removed']['item:b'], 'minutes:delete')

    def test_countdown_does_not_refresh_and_near_does_not_retain(self):
        warm = {'type': 'core.Boolean', 'label': '温热', 'value': True, 'remaining_minutes': 30}
        first = advance(self.start, turn(changes={'items': {
            'tea': tea(IDLE, extensions={'warm': warm}),
            'book': {'name': '书', 'location': {'target': 'tea', 'relation': 'near'}}}}))
        after = advance(first, turn(20))
        self.assertNotIn('tea', after['items'])
        self.assertEqual(after['items']['book']['location']['scene'], 'street')
        self.assertIsNone(after['items']['book']['location']['target'])

    def test_holder_and_container_dependencies(self):
        first = advance(self.start, turn(changes={'items': {
            'box': tea(), 'tea': tea(location={'target': 'box', 'relation': 'inside'})}}))
        held = advance(first, turn(changes={'characters': {'anna': {'inventory': ['box']}}}))
        self.assertTrue({'tea', 'box'} <= held['items'].keys())
        released = advance(held, turn(changes={'characters': {'anna': {'inventory': []}}}))
        self.assertFalse({'tea', 'box'} & released['items'].keys())
        stable = advance(first, turn(changes={'items': {'tea': {'lifecycle': None}}}))
        self.assertIn('box', stable['items'])

    def test_pending_and_extension_dependencies(self):
        ref = {'type': 'core.ItemRef', 'label': '线索', 'value': 'tea', 'lifecycle': {'policy': 'temporary', 'turns': 2}}
        first = advance(self.start, turn(changes={'items': {'tea': tea()}, 'world': {'extensions': {'clue': ref}}},
            schedule=[{'scene': 'street', 'kind': 'temperature', 'target': 'tea', 'after': 5, 'value': '19'}]))
        second = advance(first, turn())
        third = advance(second, turn(4))
        self.assertNotIn('clue', third['world']['extensions'])
        self.assertIn('tea', third['items'])
        self.assertNotIn('tea', advance(third, turn(1))['items'])
        promoted = advance(second, turn(changes={'world': {'extensions': {'clue': {'lifecycle': None}}}}))
        self.assertIn('tea', advance(promoted, turn(100))['items'])

    def test_graph_cycle_and_weak_edges(self):
        a, b = 'node:a', 'node:b'
        data = {'node_types': {'graph.Prop': {}}, 'nodes': {
            'a': {'type': 'graph.Prop', 'lifecycle': TTL}, 'b': {'type': 'graph.Prop', 'lifecycle': TTL},
            'permanent': {'type': 'graph.Prop'}},
            'edge_types': {'graph.Link': {'source': 'graph.Prop', 'target': 'graph.Prop'},
                           'graph.Own': {'source': 'core.Character', 'target': 'graph.Prop'}},
            'edges': {'forward': {'type': 'graph.Link', 'source': a, 'target': b, 'strength': 'strong'},
                      'backward': {'type': 'graph.Link', 'source': b, 'target': a, 'strength': 'strong'},
                      'root': {'type': 'graph.Own', 'source': 'character:anna', 'target': a}}}
        first = WorldGraph(self.start).commit(turn(graph=data))
        weak = first.commit(turn())
        self.assertEqual(set(weak.snapshot['graph']['nodes']), {'permanent'})
        self.assertFalse(weak.snapshot['graph']['edges'])
        self.assertEqual(weak.gc_report['removed']['edge:root'], 'endpoint')
        data['edges']['root'].update(strength='strong', lifecycle={'policy': 'temporary', 'minutes': 5})
        first = WorldGraph(self.start).commit(turn(graph=data))
        kept = first.commit(turn(4))
        self.assertEqual(set(kept.gc_report['protected']), {a, b})
        self.assertFalse(kept.commit(turn(1)).snapshot['graph']['edges'])
        self.assertEqual(len(first.snapshot['graph']['edges']), 3)

    def test_rule_deadline_and_source_root(self):
        graph = magic()
        graph['nodes']['gem']['lifecycle'] = TTL
        graph['rules']['glow']['source'] = 'node:gem'
        for key in ('slow', 'fast'):
            graph['edges'][key]['lifecycle'] = {'policy': 'temporary', 'minutes': 3}
        base = initial(story_id='herbalist')
        first = advance(base, turn(6, graph=graph))
        second = advance(first, turn(10))
        self.assertEqual(second['graph']['nodes']['gem']['properties']['energy'], 21)
        self.assertEqual(set(second['graph']['edges']), {'sense'})
        self.assertFalse(advance(second, turn(graph={'rules': {'glow': None}}))['graph']['nodes'])

    def test_summary_and_conflict(self):
        obj = tea({**TTL, 'action': 'summarize', 'detail': DETAIL})
        first = WorldGraph(self.start).commit(turn(changes={'items': {'a': obj, 'b': obj}}))
        second = first.commit(turn())
        self.assertEqual(second.snapshot['scenes']['street']['details'], {'tea': '半杯凉茶'})
        self.assertEqual(len(second.gc_report['removed']), 2)
        full = {f'k{i}': 'x' for i in range(24)}
        for details in (full, {'tea': '已泼洒'}):
            waiting = first.commit(turn(changes={'scenes': {'street': {'details': details}}}))
            self.assertEqual(waiting.gc_report['protected']['item:a'], 'detail_conflict')
            self.assertEqual(waiting.snapshot['scenes']['street']['details'], details)
        self.assertIn('details:street', first.commit(turn(changes={'scenes': {'street': {'details': full}}})).stats()['warnings'])

    def test_strict_and_atomic(self):
        world = WorldGraph(self.start)
        for life in [{'policy': 'temporary'}, {'policy': 'scoped'}, {**TTL, 'turns': True},
                     {**TTL, 'minutes': 0}, {**TTL, 'action': 'demote'}, {**TTL, 'created_turn': 1},
                     {**TTL, 'action': 'demote', 'detail': {**DETAIL, 'scene': 'missing'}}]:
            with self.subTest(life=life), self.assertRaises(ValueError):
                world.commit(turn(changes={'items': {'tea': tea(life)}}))
        for draft in [turn(touch=['item:missing']), turn(changes={'tracking': {'turn': 8}}),
                      turn(changes={'scenes': {'street': {'details': {'bad': 'x' * 161}}}}),
                      turn(changes={'scenes': {'street': {'details': {f'k{i}': 'x' for i in range(25)}}}})]:
            with self.assertRaises(ValueError):
                world.commit(draft)
        self.assertEqual(world.snapshot, self.start)

    def test_remote_extension_keeps_item_until_release(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, self.start)
        ref = {'type': 'core.ItemRef', 'label': '茶', 'value': 'tea'}
        tree.play(db, turn(changes={'items': {'tea': tea()}, 'scenes': {
            'remote': {'name': '远方', 'extensions': {'clue': ref}}}}))
        kept = tree.play(db, turn())
        self.assertIn('tea', tree.load(db, kept)['items'])
        released = tree.play(db, turn(changes={'scenes': {'remote': {'extensions': {'clue': None}}}}))
        self.assertNotIn('tea', tree.load(db, released)['items'])

    def test_timeline_and_remote_roots(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, self.start)
        first = tree.play(db, turn(changes={'items': {'tea': tea()}}))
        view = tree.reader(db, first)
        self.assertIn('tea', view.preview(turn(30))['items'])
        second = tree.play(db, turn())
        self.assertNotIn('tea', tree.load(db, second)['items'])
        tree.mark(db, '别线', first, branch=True)
        alternate = tree.play(db, turn(changes={'characters': {'anna': {'inventory': ['tea']}}}))
        self.assertIn('tea', tree.load(db, alternate)['items'])
        tree.move(db, first)
        self.assertEqual(tree.load(db, first)['tracking']['turn'], 1)
        self.assertNotIn('tea', tree.load(db, second)['items'])

    def test_reject_native_candidate_removing_tracking(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, self.start)
        info = db.info()
        # Use a real candidate so that only the missing lifecycle counters are invalid.
        candidate, frame = db._begin('control', {'who': 'anna'}, 'main', info['branches']['main'], 'no-tracking')
        after = switch_control(frame['state'], 'anna')
        del after['tracking']
        with self.assertRaisesRegex(ValueError, 'invalid world counter'):
            db._finish(candidate, after, frame['private'], {}, False)
        self.assertEqual(db.info(), info)
        self.assertIsNone(db.receipt('no-tracking'))
        self.assertEqual(list(tree.nodes(db)), [(0, None, 0)])
        self.assertEqual(tree.reader(db, 0).hot['tracking'], self.start['tracking'])
