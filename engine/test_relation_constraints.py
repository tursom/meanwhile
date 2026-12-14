"""Relation families on in-memory snapshots, using the real graph and GC pipeline."""

from copy import deepcopy
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from contracts import for_registry
import lifecycle
import relation_constraints as rc
import setting
from state import advance, initial, normalize
from test_type_modules import turn
import timeline
from worldgraph import WorldGraph, intervals


TTL = {'policy': 'temporary', 'turns': 1}
SLOT = {'type': 'core.Text', 'label': '槽位', 'audience': 'hidden', 'importance': 'normal'}
LINK = {'source': 'graph.Box', 'target': 'graph.Box', 'fields': {'slot': SLOT}, 'unique': False}
FAMILY = {'relations': ['graph.Red', 'graph.Blue']}


def node(**options):
    return {'type': 'graph.Box', **options}


def edge(a='a', b='b', kind='Red', slot='one', **options):
    return {'type': 'graph.' + kind, 'source': 'node:' + a, 'target': 'node:' + b,
            'properties': {'slot': slot}, **options}


def task(ref='edge:bc'):
    return {'tick': {'owner': ref, 'field': 'slot', 'op': 'set', 'value': 'one', 'after': 3}}


class RelationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = initial(seed=1)

    def world(self, *, nodes=None, edges=None, types=None, families=None, **rules):
        state = deepcopy(self.base)
        state['rewrites']['constraints'] = families or {'demo.Group': {**FAMILY, **rules}}
        state['graph'].update(node_types={'graph.Box': {}, 'graph.Tag': {}},
                              edge_types={'graph.Red': LINK, 'graph.Blue': LINK, 'graph.Other': LINK, **(types or {})},
                              nodes={k: node() for k in 'abc'} if nodes is None else nodes,
                              edges={'ab': edge()} if edges is None else edges)
        return normalize(state)

    def test_link_empty_families_and_reject_open_ended_declarations(self):
        for rule in ({'incoming': {}}, {'outgoing': {'min': True}}, {'incoming': {'max': -1}},
                     {'outgoing': {'min': 2, 'max': 1}}, {'acyclic': 1}, {'unique': []},
                     {'unique': ['slot', 'slot']}, {'unique': [['slot', 'source'], ['source', 'slot']]},
                     {'unique': ['missing']}, {'target': 'graph.Tag'}, {'source': ['graph.Box', 'graph.Box']},
                     {'incoming': {'min': 1, 'scope': 'graph.Tag'}}, {'on_target_delete': 'execute'},
                     {'relations': ['graph.Red', 'graph.Red']}, {'relations': ['graph.Missing']},
                     {'relations': ['composition.HasPart']}, {'relations': ['core.Carries']},
                     {'on_source_delete': 'cascade', 'on_target_delete': 'cascade'}, {'script': 'run'},
                     {'visibility': 'ownership_path'}, {'unique': None}):
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                self.world(nodes={}, edges={}, **rule)
        with self.assertRaisesRegex(ValueError, '重复'):
            self.world(families={'demo.A': FAMILY, 'demo.B': {'relations': ['graph.Blue']}})
        for fields in ({}, {'slot': {**SLOT, 'type': 'core.Integer'}}):
            with self.assertRaisesRegex(ValueError, '字段'):
                self.world(types={'graph.Blue': {**LINK, 'fields': fields}}, unique=['source', 'slot'])

    def test_union_unique_and_final_swap(self):
        rules = {'unique': [['source', 'slot'], ['source', 'target']]}
        state = self.world(edges={'ab': edge(), 'ac': edge('a', 'c', 'Blue', 'two')}, **rules)
        with self.assertRaisesRegex(ValueError, '唯一键'):
            advance(state, turn(graph={'property_edits': {'edge:ac': {'slot': 'one'}}}))
        with self.assertRaisesRegex(ValueError, '唯一键'):
            advance(state, turn(graph={'edges': {'ac': edge('a', 'b', 'Blue', 'two')}}))
        changed = advance(state, turn(graph={'property_edits': {
            'edge:ab': {'slot': 'two'}, 'edge:ac': {'slot': 'one'}}}))
        self.assertEqual(changed['graph']['edges']['ab']['properties']['slot'], 'two')
        self.assertEqual(state['graph']['edges']['ab']['properties']['slot'], 'one')

    def test_numeric_decimal_key_and_relation_guards(self):
        spec = {**LINK, 'fields': {'slot': {**SLOT, 'type': 'core.Decimal'}}}
        with self.assertRaisesRegex(ValueError, '唯一键'):
            self.world(types={'graph.Red': spec, 'graph.Blue': spec}, unique=['slot'],
                       edges={'ab': edge(slot='1.0'), 'bc': edge('b', 'c', 'Blue', '1.00')})
        for change in ({'enabled': False}, {'lifecycle': TTL}, {'target': 'node:missing'},
                       {'source': 'character:anna'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.world(edges={'ab': edge(**change)})
        state = self.world()
        with self.assertRaisesRegex(ValueError, '改写'):
            advance(state, turn(graph={'edge_types': {'graph.Blue': {**LINK, 'target': 'graph.Tag'}}}))

    def test_polymorphic_degree_domain_includes_isolates(self):
        types = {'graph.Blue': {**LINK, 'source': 'core.Character'}}
        rules = {'source': {'one_of': ['graph.Box', 'core.Character']}, 'target': 'graph.Box',
                 'outgoing': {'scope': 'core.Character', 'min': 1}, 'incoming': {'max': 1}}
        links = {who: {**edge(b=key, kind='Blue'), 'source': 'character:' + who}
                 for who, key in zip(self.base['characters'], 'abc', strict=False)}
        state = self.world(types=types, edges=links, **rules)
        with self.assertRaisesRegex(ValueError, '基数'):
            advance(state, turn(graph={'edges': {'anna': None}}))
        with self.assertRaisesRegex(ValueError, '基数'):
            advance(state, turn(graph={'edges': {'extra': edge('c', 'a')}}))
        for side in ('incoming', 'outgoing'):
            with self.subTest(side=side), self.assertRaisesRegex(ValueError, '基数'):
                self.world(edges={}, **{side: {'min': 1}})
            with self.assertRaisesRegex(ValueError, '基数'):
                self.world(**{side: {'max': 0}})

    def test_union_cycles_and_cross_family_cascade_cycle(self):
        edges = {'ab': edge(), 'bc': edge('b', 'c', 'Blue'), 'ca': edge('c', 'a')}
        with self.assertRaisesRegex(ValueError, '成环'):
            self.world(edges=edges, acyclic=True)
        with self.assertRaisesRegex(ValueError, '级联.*成环'):
            self.world(edges=edges, families={'demo.A': {'relations': ['graph.Red'], 'on_source_delete': 'cascade'},
                                              'demo.B': {'relations': ['graph.Blue'], 'on_source_delete': 'cascade'}})
        with self.assertRaisesRegex(ValueError, '成环'):
            self.world(edges={'aa': edge('a', 'a')}, on_target_delete='cascade')

    def test_both_delete_directions_and_deliberate_unlink(self):
        for side, key in [('source', 'a'), ('target', 'b')]:
            deletion = {'nodes': {key: None}}
            for policy in ('restrict', 'detach', 'cascade'):
                with self.subTest(side=side, policy=policy):
                    state = self.world(**{f'on_{side}_delete': policy})
                    if policy == 'restrict':
                        with self.assertRaisesRegex(ValueError, 'restrict'):
                            advance(state, turn(graph=deletion))
                        result = advance(state, turn(graph={**deletion, 'edges': {'ab': None}}))
                    else:
                        result = advance(state, turn(graph=deletion))
                    self.assertFalse(result['graph']['edges'])
                    expected = {'c'} if policy == 'cascade' else set('abc') - {key}
                    self.assertEqual(result['graph']['nodes'].keys(), expected)

    def test_cascade_conflicts_and_atomicity(self):
        links = {'ab': edge(), 'bc': edge('b', 'c', 'Blue')}
        state = advance(self.world(edges=links, on_source_delete='cascade'), turn(timers=task()))
        saved = deepcopy(state)
        dead = {'nodes': {'a': None}}
        for graph in ({'nodes': {'a': None, 'c': node()}},
                      {**dead, 'property_edits': {'edge:bc': {'slot': 'one'}}},
                      {**dead, 'edges': {'ab': edge('b', 'c')}},
                      {**dead, 'edges': {'dangling': edge('a', 'c')}},
                      {**dead, 'edges': {'new': edge('c', 'b', 'Other')}}):
            with self.subTest(graph=graph), self.assertRaises(ValueError):
                advance(state, turn(graph=graph))
        with self.assertRaisesRegex(ValueError, '到期'):
            advance(state, turn(minutes=3, graph=dead))
        result = advance(state, turn(minutes=3, graph=dead, timers={'tick': None}))
        self.assertFalse(result['graph']['nodes'] or result['timers'])
        self.assertEqual(state, saved)

    def test_external_strong_reference_and_unrelated_dangling_edge(self):
        state = self.world(edges={'ab': edge(), 'cb': edge('c', 'b', 'Other', strength='strong')},
                           on_source_delete='cascade')
        with self.assertRaisesRegex(ValueError, '强引用'):
            advance(state, turn(graph={'nodes': {'a': None}}))
        with self.assertRaisesRegex(ValueError, '悬空'):
            advance(state, turn(graph={'nodes': {'c': None}}))
        after = advance(state, turn(graph={'nodes': {'a': None}, 'edges': {'cb': None}}))
        self.assertEqual(set(after['graph']['nodes']), {'c'})

    def test_gc_minimum_restrict_and_detach(self):
        nodes = {'a': node(lifecycle=TTL), 'b': node()}
        for rules, kept in [({'on_source_delete': 'restrict'}, True), ({'on_source_delete': 'detach'}, False),
                            ({'incoming': {'min': 1}}, True)]:
            links = {'ab': edge(), 'ba': edge('b', 'a', 'Blue')}
            state = self.world(nodes=nodes, edges=links, **rules)
            result = WorldGraph(state).commit(turn())
            self.assertEqual('node:a' in result.gc_report['protected'], kept)
            self.assertEqual('a' in result.snapshot['graph']['nodes'], kept)
        state = self.world(nodes={k: node(lifecycle=TTL) for k in 'ab'}, on_target_delete='restrict')
        self.assertFalse(advance(state, turn())['graph']['nodes'])

    def test_gc_chain_restores_implicit_children_and_prunes_weak_tasks(self):
        links = {'ab': edge(), 'bc': edge('b', 'c', 'Blue')}
        nodes = {'a': node(lifecycle={'policy': 'temporary', 'minutes': 2}), **{k: node() for k in 'bcd'}}
        for target in 'abc':
            held = self.world(nodes=nodes, edges={**links, 'pin': edge('d', target, 'Other', strength='strong')},
                              on_source_delete='cascade')
            world = WorldGraph(held).commit(turn(minutes=2, timers=task()))
            self.assertEqual(set(world.gc_report['protected']), {'node:' + k for k in 'abc'})
            released = world.commit(turn(graph={'edges': {'pin': None}}))
            self.assertEqual(released.gc_report['removed']['node:c'], 'cascade')
            self.assertFalse(released.snapshot['timers'])
            self.assertEqual(set(released.snapshot['graph']['nodes']), {'d'})
        state = self.world(nodes=nodes, edges=links, on_source_delete='cascade')
        steps = [(set(g.snapshot['graph']['nodes']), duration) for g, duration in intervals(WorldGraph(state), 4)]
        self.assertEqual(steps, [(set('abcd'), 2), ({'d'}, 2)])

    def test_gc_conflict_only_for_actual_losses(self):
        links = {'ab': edge(), 'bc': edge('b', 'c', 'Blue')}
        nodes = {'a': node(lifecycle=TTL), **{k: node() for k in 'bcd'}}
        for protected in (False, True):
            if protected:
                links['pin'] = edge('d', 'c', 'Other', strength='strong')
            previous = self.world(nodes=nodes, edges=links, on_source_delete='cascade')
            state = deepcopy(previous)
            state['tracking']['turn'] += 1
            draft = turn(graph={'property_edits': {'edge:bc': {'slot': 'two'}}})
            request = for_registry(state['definitions']).turn.model_validate(draft)
            request.graph._apply(state['graph'], state['definitions'])
            lifecycle.update(previous, state, request)
            if protected:
                self.assertFalse(lifecycle.collect(state, previous=previous, request=request)['removed'])
                self.assertEqual(state['graph']['edges']['bc']['properties']['slot'], 'two')
            else:
                with self.assertRaisesRegex(ValueError, '同时写入'):
                    lifecycle.collect(state, previous=previous, request=request)

    def test_turn_rolls_back_write_to_collected_descendant(self):
        data = self.world(nodes={'a': node(lifecycle=TTL), 'b': node(), 'c': node()},
                          edges={'ab': edge(), 'bc': edge('b', 'c', 'Blue')}, on_source_delete='cascade')
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, data)
        draft = turn(graph={'property_edits': {'edge:bc': {'slot': 'two'}}})
        with self.assertRaisesRegex(ValueError, '同时写入'):
            timeline.play(db, draft)
        self.assertEqual(timeline.active(db)[1], 0)
        self.assertEqual(timeline.load(db, 0), data)

    def test_gc_target_cascade_and_deferred_residue(self):
        residue = {'scene': 'street', 'key': 'trace', 'text': '留痕'}
        nodes = {'a': node(), 'b': node(lifecycle={**TTL, 'action': 'demote', 'detail': residue})}
        state = self.world(nodes=nodes, on_target_delete='cascade')
        state['scenes']['street']['details'] = {'trace': '已有'}
        held = WorldGraph(state).commit(turn())
        self.assertEqual(held.gc_report['protected'], {'node:b': 'detail_conflict', 'node:a': 'reference'})
        released = held.commit(turn(changes={'scenes': {'street': {'details': {'trace': None}}}}))
        self.assertFalse(released.snapshot['graph']['nodes'])
        self.assertEqual(released.snapshot['scenes']['street']['details']['trace'], '留痕')

    def test_cascade_cannot_touch_native_composition_or_ledger(self):
        with self.assertRaisesRegex(ValueError, '原生'):
            self.world(types={'graph.Blue': {**LINK, 'target': 'core.Item'}}, on_source_delete='cascade')
        state = self.world(on_source_delete='cascade')
        for definition in ({'role': 'part'}, {'slots': {'left': {}}}):
            state['definitions']['nodes']['graph.Box'] = definition
            with self.assertRaisesRegex(ValueError, '组合'):
                rc.validate(state)
        state = self.world(on_source_delete='cascade')
        state['rewrites']['ledgers']['demo.Book'] = {
            'quantity': 'core.Integer', 'relations': ['graph.Red'], 'accounts': {'node:b': {}}}
        with self.assertRaisesRegex(ValueError, '受保护'):
            rc.validate(state)

    def test_composition_sweep_cannot_hide_restrict_or_cascade(self):
        config = setting.story('old-town').model_copy(deep=True)
        self.enterContext(patch.object(setting, 'story', return_value=config))
        config.definitions = {
            'nodes': {'story.Part': {'role': 'part'}, 'story.Tag': {}},
            'edges': {'story.Link': {'source': 'story.Part', 'target': 'story.Tag'}},
            'archetypes': {'story.Agent': {'capabilities': [], 'slots': {
                'slot': {'label': '标记', 'accepts': ['story.Part']}}}}}
        config.cast_archetypes = dict.fromkeys(config.cast, 'story.Agent')
        config.creation = {}
        config.starts[config.default_start] = setting.Start()
        start = initial(seed=1)
        start['graph']['nodes'] = {'p': {'type': 'story.Part'}, 'tag': {'type': 'story.Tag'}}
        start['graph']['edges'] = {
            'mount': {'type': 'composition.HasPart', 'source': 'character:anna', 'target': 'node:p',
                      'properties': {'slot': 'slot'}},
            'link': {'type': 'story.Link', 'source': 'node:p', 'target': 'node:tag'}}
        delete = turn(actions=[{'id': 'drop', 'type': 'composition.Delete', 'roles': {'part': 'node:p'}}])
        for policy in ('restrict', 'cascade'):
            start['rewrites']['constraints'] = {'demo.Group': {'relations': ['story.Link'], 'on_source_delete': policy}}
            state = normalize(start)
            if policy == 'restrict':
                with self.assertRaisesRegex(ValueError, 'restrict'):
                    advance(state, delete)
            else:
                self.assertFalse(advance(state, delete)['graph']['nodes'])

    def test_real_ledger_pins_empty_account_and_batch_during_gc(self):
        examples = Path(__file__).resolve().parents[1] / 'examples'
        self.enterContext(patch.object(setting, 'STORIES', examples))
        setting.story.cache_clear()
        self.addCleanup(setting.story.cache_clear)
        start = initial(story_id='eye-rewrites', seed=1)
        for key, kind in [('sink', 'story.Sink'), ('batch', 'story.Batch')]:
            state = deepcopy(start)
            graph = state['graph']
            graph['node_types']['graph.Box'] = {}
            graph['nodes']['a'] = node(lifecycle=TTL)
            graph['edge_types']['graph.Link'] = {'source': 'graph.Box', 'target': kind}
            graph['edges']['link'] = {'type': 'graph.Link', 'source': 'node:a', 'target': 'node:' + key}
            state['rewrites']['constraints'] = {'demo.Group': {'relations': ['graph.Link'], 'on_source_delete': 'cascade'}}
            state = normalize(state)
            with self.assertRaisesRegex(ValueError, '账本'):
                advance(state, turn(graph={'nodes': {'a': None}}))
            held = WorldGraph(state).commit(turn())
            self.assertIn('node:a', held.gc_report['protected'])
            self.assertEqual(held.snapshot['graph'], state['graph'])

    def test_timeline_action_conflict_and_no_partial_removal(self):
        state = self.world(on_source_delete='cascade')
        state['rewrites']['transforms']['demo.Read'] = {
            'roles': {'box': 'graph.Box'}, 'effects': [], 'record': {'type': 'demo.Read'}}
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, normalize(state))
        delete = {'nodes': {'a': None}}
        action = {'id': 'read', 'type': 'demo.Read', 'roles': {'box': 'node:b'}}
        with self.assertRaisesRegex(ValueError, '动作冲突'):
            timeline.play(db, turn(actions=[action], graph=delete))
        self.assertEqual(timeline.active(db)[1], 0)
        preview = timeline.reader(db, 0).preview(turn(graph=delete))
        node_id = timeline.play(db, turn(graph=delete))
        self.assertEqual(preview['graph'], timeline.load(db, node_id)['graph'])
        self.assertEqual(set(preview['graph']['nodes']), {'c'})
        self.assertEqual(set(timeline.load(db, 0)['graph']['nodes']), set('abc'))
