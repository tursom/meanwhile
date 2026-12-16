"""The runtime consumes portable JSON only, not authoring code."""
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

from compiler import expressions
from domains import rulebook, rules
from runtime import adjustments, reducers
import setting
import state
from native_db import temporary
import timeline as tree
import type_modules
import visits
from type_system.registry import TypeRegistry
from worldgraph import EDGES, NODES, WorldGraph


def turn(minutes=5, **extra):
    return {'minutes': minutes, 'input': '等一会儿', 'narration': '钟表滴答。', **extra}


def stamina(data):
    return data['characters']['anna']['body']['stamina']['current']


def magic():
    def field(kind):
        return {'type': kind, 'label': '能量', 'audience': 'public', 'importance': 'normal'}

    return {
        'node_types': {'graph.Crystal': {'fields': {'energy': field('std.Percentage'), 'rate': field('core.Integer'),
                                             'lit': field('core.Boolean'), 'name': field('core.Text')}},
                       'graph.Other': {'fields': {'energy': field('core.Integer')}}},
        'nodes': {'gem': {'type': 'graph.Crystal', 'properties': {'energy': 95, 'rate': 2, 'lit': True, 'name': '石'}},
                  'other': {'type': 'graph.Other', 'properties': {'energy': 1}}},
        'edge_types': {'graph.Charge': {'source': 'core.Character', 'target': 'graph.Crystal',
                                  'fields': {'power': field('core.Integer'), 'loss': field('std.Percentage')}}},
        'edges': {'link': {'type': 'graph.Charge', 'source': 'character:anna', 'target': 'node:gem',
                           'properties': {'power': 2, 'loss': 4}}}}


def graph_pack():
    return {'ir': rulebook.IR, 'id': 'magic', 'version': '1.0.0', 'requires': {}, 'rules': [
        {'id': 'charge', 'on': 'time_elapsed', 'select': {'kind': 'node', 'type': 'graph.Crystal'}, 'effects': [
            {'op': 'adjust', 'field': 'energy', 'when': {'op': 'lt', 'args': [{'get': 'properties.energy'}, 100]},
             'value': {'op': 'mul', 'args': [{'get': 'properties.rate'}, {'get': 'event.minutes'}]}}]},
        {'id': 'decay', 'on': 'time_elapsed', 'select': {'kind': 'edge', 'type': 'graph.Charge'}, 'effects': [
            {'op': 'adjust', 'field': 'power', 'when': True,
             'value': {'op': 'sub', 'args': [0, {'get': 'properties.loss'}]}},
            {'op': 'adjust', 'field': 'loss', 'when': True, 'value': -10}]}]}


class RuleTest(unittest.TestCase):
    def setUp(self):
        self.pack, = setting.load_rulesets(['demo.rest'])

    def test_vectors(self):
        vectors = json.loads((setting.ROOT / 'examples/rules-v2.vectors.json').read_text())
        schema = rulebook.schema()
        Draft202012Validator.check_schema(schema)
        packs = setting.load_rulesets(vectors['packages'])
        for pack in packs:
            Draft202012Validator(schema).validate(pack)
            self.assertEqual(pack['ir'], vectors['ir'])
        self.assertEqual(rulebook.manifest(packs), vectors['manifest'])
        definitions = type_modules.builtin_definitions(stdlib=vectors['stdlib'])
        for case in vectors['cases']:
            person = deepcopy(case.get('person', vectors['person']))
            data = {'definitions': definitions, 'rulesets': packs, 'graph': {}, 'characters': {'one': person}}
            minutes = case.get('minutes', vectors['minutes'])
            with self.subTest(case=case):
                if 'error' in case:
                    with self.assertRaisesRegex(ValueError, '溢出'):
                        rules.settle(data, minutes, {})
                else:
                    effects = rules.settle(data, minutes, {})
                    self.assertEqual({e['field']: e['after'] for e in effects}, case['changes'])

    def test_compiled_program_is_local_detached_and_uses_shared_scalars(self):
        effect = self.pack['rules'][0]['effects'][0]
        effect['when']['op'] = 'ne'
        other = deepcopy(self.pack)
        other['id'] = 'other'
        other['rules'][0]['effects'][0].update(when=True, value=-3)
        selection, = rulebook.compile_bundle([self.pack, other])
        self.assertEqual(selection.writes, {'body.stamina'})
        first, second = selection.effects
        self.assertEqual(first.target, second.target)
        self.assertEqual([s['op'] for s in first.guard.steps], ['eq', 'not'])
        self.assertEqual(first.guard.steps[0]['args'],
                         [{'field': selection.inputs['person.posture']}, selection.symbols['lying']])
        effect.clear()
        frame = {selection.inputs['event.minutes']: 5, selection.inputs['person.posture']: 0, first.target: 60}
        before = frame.copy()
        with patch.object(expressions, 'evaluate', wraps=expressions.evaluate) as evaluate, \
                patch.object(reducers, 'reduce_values', wraps=reducers.reduce_values) as reduce:
            result = adjustments.contributions(tuple(selection.effects), frame, check=rules.checked)
        self.assertEqual(frame, before)
        self.assertEqual(result, {first.target: 7})
        self.assertEqual([call.args[0]['op'] for call in evaluate.call_args_list], ['eq', 'not', 'mul'])
        reduce.assert_called_once_with('sum', [10, -3])

    def test_unknown_is_strict_but_guard_and_target_gate_delta(self):
        data = self.start()
        effect = self.pack['rules'][0]['effects'][0]
        overflow = {'op': 'add', 'args': [rulebook.LIMIT, 1]}
        effect.update(when=False, value={'op': 'sub', 'args': [overflow, 1]})
        self.assertEqual(rules.settle(data, 1, {}), [])
        effect['when'] = True
        for person in data['characters'].values():
            person['body']['stamina']['current'] = None
        self.assertEqual(rules.settle(data, 1, {}), [])
        anna = data['characters']['anna']
        anna['body']['stamina']['current'] = 60
        with self.assertRaisesRegex(ValueError, '溢出'):
            rules.settle(data, 1, {})
        anna['body']['health'] = None
        effect['value'] = {'op': 'add', 'args': [{'get': 'person.body.health'}, overflow]}
        with self.assertRaisesRegex(ValueError, '溢出'):
            rules.settle(data, 1, {})
        effect.update(when={'op': 'or', 'args': [True, {'op': 'eq', 'args': [{'get': 'person.body.health'}, 0]}]},
                      value=1)
        self.assertEqual(rules.settle(data, 1, {}), [])
        self.assertEqual(stamina(data), 60)

    def test_story_pack_temperature_and_seal_boundaries(self):
        for story, warm, extreme, loss in [('aoxue', 18, 0, 2), ('pilbara', 28, 36, 3)]:
            with self.subTest(story=story):
                data = state.initial(story_id=story, seed=1)
                actor = data['controlled_id']
                person = data['characters'][actor]
                person['posture'] = 'lying'
                person['body']['stamina']['current'] = 60
                person['mind']['stress'] = 20
                scene = data['scenes'][person['spatial']['scene']]
                scene['environment'] = {'temperature': warm}
                if story == 'pilbara':
                    seal = data['graph']['nodes']['basalt_seal']['properties']
                    seal.update(integrity=69, pressure=-44)
                effects = rules.settle(data, 7, {})
                self.assertEqual({e['field']: e['after'] for e in effects if e['actor'] == actor},
                                 {'body.stamina': 67, 'mind.stress': 15})
                if story == 'pilbara':
                    self.assertEqual(seal['pressure'], -45)
                scene['environment']['temperature'] = extreme
                rules.settle(data, 7, {})
                self.assertEqual(person['body']['stamina']['current'], 67 - loss)
                self.assertEqual(person['mind']['stress'], 15)
                if story == 'pilbara':
                    self.assertEqual(seal['pressure'], -45)

    def test_invalid_ir(self):
        expr = 1
        for _ in range(rulebook.MAX_DEPTH):
            expr = {'op': 'add', 'args': [expr, 1]}
        for bad in [{'field': 'body.stamina.current'}, {'field': 'body.stamina.capacity'}, {'op': 'python'},
                    {'value': {'get': 'person.body.stamina.current'}}, {'when': 1}, {'value': True},
                    {'value': 1.0}, {'value': expr}, {'value': rulebook.LIMIT + 1},
                    {'value': {'op': 'mul', 'args': [True, 2]}}, {'when': {'op': 'lt', 'args': [1]}},
                    {'when': {'op': 'eq', 'args': [True, 1]}}, {'script': 'pass'},
                    {'when': {'op': 'eq', 'args': [{'get': 'person.posture'}, 1]}},
                    {'value': {'op': 'add', 'args': ['lying', 1]}}, {'value': {'field': 'p0'}},
                    {'when': {'op': 'lte', 'args': [1, 2]}}, {'value': {'op': 'div', 'args': [4, 2]}}]:
            pack = deepcopy(self.pack)
            pack['rules'][0]['effects'][0].update(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rulebook.validate_pack(pack)
        for bad in [{'id': '../outside'}, {'rules': self.pack['rules'] * 2}]:
            with self.assertRaises(ValueError):
                rulebook.validate_pack({**self.pack, **bad})
        with self.assertRaisesRegex(ValueError, 'duplicate JSON object key'):
            rulebook.parse(b'{"ir":1,"ir":2}')
        with self.assertRaises(ValueError):
            setting.load_rulesets(['../test'])

    def test_graph_ir_boundaries(self):
        self.assertEqual(rulebook.NATIVE_TYPES, NODES | EDGES)
        schema = Draft202012Validator(rulebook.schema())
        for bad in [{**self.pack, 'ir': 'story.rules/1'},
                    {**self.pack, 'rules': [{**self.pack['rules'][0], 'select': 'Character'}]}]:
            self.assertFalse(schema.is_valid(bad))
            with self.assertRaises(ValueError):
                rulebook.validate_pack(bad)
        pack = graph_pack()
        schema.validate(pack)
        self.assertEqual(rulebook.parse(json.dumps(pack).encode()), pack)
        for bad in ['Node', {}, {'kind': 'node'}, {'kind': 'item', 'type': 'graph.Crystal'},
                    {'kind': 'node', 'type': 'Crystal'}, {'kind': 'edge', 'type': 'Charge'},
                    {'kind': 'edge', 'type': '*'}, {'kind': 'node', 'type': 'graph.Crystal', 'id': 'gem'},
                    *({'kind': 'node', 'type': name} for name in NODES | EDGES)]:
            data = graph_pack()
            data['rules'][0]['select'] = bad
            with self.subTest(select=bad):
                self.assertFalse(schema.is_valid(data))
                with self.assertRaises(ValueError):
                    rulebook.validate_pack(data)
        for bad in [{'field': 'body.satiety'}, {'field': 'properties.energy'}, {'field': '../cost'},
                    {'op': 'set'}, {'value': {'get': 'person.body.satiety'}}, {'value': {'get': 'room.humidity'}},
                    {'value': {'get': 'source'}}, {'value': {'get': 'properties.x.y'}}]:
            data = graph_pack()
            data['rules'][0]['effects'][0].update(bad)
            with self.subTest(effect=bad):
                self.assertFalse(schema.is_valid(data))
                with self.assertRaises(ValueError):
                    rulebook.validate_pack(data)
        self.pack['rules'][0]['effects'][0]['value'] = {'get': 'properties.energy'}
        self.assertFalse(schema.is_valid(self.pack))
        with self.assertRaises(ValueError):
            rulebook.validate_pack(self.pack)

    def test_character_paths_and_schema(self):
        schema = Draft202012Validator(rulebook.schema())
        effect = self.pack['rules'][0]['effects'][0]
        effect.update(field='body.health', value={'get': 'person.body.stamina.capacity'})
        schema.validate(rulebook.validate_pack(self.pack))
        for field in ('body.stamina.current', 'body.stamina.capacity', 'posture', 'body..health',
                      'body.health.extra-value', '__class__', 'a.' * 8 + 'b'):
            effect['field'] = field
            with self.subTest(field=field):
                self.assertFalse(schema.is_valid(self.pack))
                with self.assertRaises(ValueError):
                    rulebook.validate_pack(self.pack)

    def test_native_scalars_and_resources_share_pre_turn_values(self):
        data = self.start()
        anna = data['characters']['anna']
        anna['body'].update(health=97, stamina={'current': 60, 'capacity': 63})
        anna['mind']['mood'] = -99
        self.pack['rules'][0]['effects'].extend([
            {'op': 'adjust', 'field': 'body.health', 'when': True, 'value': {'get': 'person.body.stamina'}},
            {'op': 'adjust', 'field': 'mind.mood', 'when': True, 'value': -5},
            {'op': 'adjust', 'field': 'body.satiety', 'when': True,
             'value': {'op': 'sub', 'args': [{'get': 'person.body.stamina.capacity'},
                                              {'get': 'person.body.stamina'}]}}])
        data['characters']['tursom']['body']['satiety'] = None
        result = WorldGraph(data).commit(turn())
        self.assertEqual(result.rule_effects, [
            {'actor': 'anna', 'field': 'body.health', 'before': 97, 'after': 100},
            {'actor': 'anna', 'field': 'body.satiety', 'before': 45, 'after': 48},
            {'actor': 'anna', 'field': 'body.stamina', 'before': 60, 'after': 63},
            {'actor': 'anna', 'field': 'mind.mood', 'before': -99, 'after': -100}])
        self.assertEqual(result.snapshot['characters']['anna']['body']['stamina'], {'current': 63, 'capacity': 63})

    def test_no_body_no_space_and_disabled_modules(self):
        self.pack['rules'][0]['effects'].extend([
            {'op': 'adjust', 'field': 'mind.stress', 'when': True, 'value': -2},
            {'op': 'adjust', 'field': 'mind.stress', 'when': True, 'value': {'get': 'person.body.health'}},
            {'op': 'adjust', 'field': 'mind.stress', 'when': True, 'value': {'get': 'room.temperature'}}])
        for modules in (['psychology'], None):
            person = {'mind': {'stress': 40}, 'capabilities': ['psychology.Mind']}
            data = {'definitions': type_modules.builtin_definitions(stdlib=modules), 'rulesets': [self.pack],
                    'graph': {}, 'characters': {'one': person}}
            with self.subTest(modules=modules):
                with patch.object(rules, 'MAX_GRAPH_WORK', 11), self.assertRaisesRegex(ValueError, '计算量'):
                    rules.settle(data, 1, {})
                self.assertEqual(rules.settle(data, 1, {}), [
                    {'actor': 'one', 'field': 'mind.stress', 'before': 40, 'after': 38}])
                self.assertEqual(person, {'mind': {'stress': 38}, 'capabilities': ['psychology.Mind']})

    def test_registry_driven_resource_without_body(self):
        definitions = type_modules.builtin_definitions(stdlib=[])
        actor = definitions['structs']['core.Character']
        actor['fields'].update(charge='test.Charge', score='test.Score')
        actor['properties'] = {'charge': 'test.charge', 'score': 'test.score'}
        definitions['properties'].update({'test.charge': {'type': 'test.Charge'}, 'test.score': {'type': 'test.Score'}})
        definitions['types'].update({
            'test.Charge': {'type': 'Resource', 'min': 3, 'capacity': 50, 'operations': ['increase', 'decrease']},
            'test.Score': {'type': 'Integer', 'max': 16, 'operations': ['increase', 'decrease']}})
        self.pack['rules'][0]['effects'] = [
            {'op': 'adjust', 'field': 'charge', 'when': True, 'value': -20},
            {'op': 'adjust', 'field': 'score', 'when': True, 'value': {'get': 'person.charge.capacity'}}]
        people = {'one': {'charge': {'current': 5, 'capacity': 12}, 'score': 0},
                  'two': {'charge': {'current': None, 'capacity': 17}, 'score': 0}}
        data = {'definitions': definitions, 'rulesets': [self.pack], 'graph': {}, 'characters': people}
        before = deepcopy(people)
        for invalid in ({'current': True}, {'current': 18}, {'capacity': 2}, {'capacity': rulebook.LIMIT + 1}):
            with self.subTest(invalid=invalid), patch.dict(people['two']['charge'], invalid):
                with self.assertRaises(ValueError):
                    rules.settle(data, 1, {})
            self.assertEqual(people, before)
        self.assertEqual(rules.settle(data, 1, {}), [
            {'actor': 'one', 'field': 'charge', 'before': 5, 'after': 3},
            {'actor': 'one', 'field': 'score', 'before': 0, 'after': 12},
            {'actor': 'two', 'field': 'score', 'before': 0, 'after': 16}])
        self.assertEqual(people['two']['charge'], {'current': None, 'capacity': 17})

    def test_native_binding_cannot_bypass_payments_or_readonly(self):
        data = self.start()
        effect = self.pack['rules'][0]['effects'][0]
        for field in ('cash', 'profile.identity', 'pose', 'outerwear', 'body.height', 'body.conditions',
                      'body.nonexistent', 'extensions.energy', 'intimacy.willingness', 'spatial.scene'):
            effect.update(field=field, when=False, value=1)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                rules.settle(data, 5, {})
        for field in ('body.health.capacity', 'body.height', 'profile.identity', 'pose', 'extensions.energy'):
            effect.update(field='body.health', when=False, value={'get': 'person.' + field})
            with self.subTest(read=field), self.assertRaisesRegex(ValueError, field):
                rules.settle(data, 5, {})
        effect.update(field='body.stamina', when=True, value=1)
        for group, name, edits in [('structs', 'core.Character', {'readonly': ['body']}),
                                   ('structs', 'biology.Body', {'readonly': ['stamina']}),
                                   ('structs', 'biology.Body', {'operations': []}),
                                   ('types', 'biology.Stamina', {'operations': ['set']}),
                                   ('types', 'biology.Stamina', {'operations': ['increase']})]:
            with self.subTest(name=name, edits=edits), patch.dict(data['definitions'][group][name], edits):
                with self.assertRaisesRegex(ValueError, '只读|增减'):
                    rules.settle(data, 5, {})
        self.assertEqual(stamina(data), 60)

    def test_native_conflicts_include_ancestor_and_resource_capacity(self):
        data = self.start()
        data['characters']['anna']['intimacy'] = {'tension': 10}
        self.pack['rules'][0]['effects'].append({'op': 'adjust', 'field': 'intimacy.tension', 'when': True, 'value': 1})
        world = WorldGraph(data)
        for edit in ({'intimacy': None}, {'intimacy': {'tension': {'increase': 1}}},
                     {'body': {'stamina': {'capacity': 120}}}, {'body': {'stamina': {'current': 70}}}):
            with self.subTest(edit=edit), self.assertRaisesRegex(ValueError, '重复修改'):
                world.commit(turn(changes={'characters': {'anna': edit}}))
        self.assertEqual(stamina(world.snapshot), 60)
        result = world.commit(turn(changes={'characters': {'anna': {'body': {'health': 40}}}}))
        self.assertEqual(stamina(result.snapshot), 70)
        self.assertEqual(result.snapshot['characters']['anna']['intimacy']['tension'], 11)

    def test_graph_effects_and_simultaneous_composition(self):
        data = self.start()
        data['rulesets'].append(graph_pack())
        graph = WorldGraph(data).commit(turn(graph=magic()))
        self.assertEqual([e['actor'] for e in graph.rule_effects], ['anna'])  # New types do not tick yet.
        self.assertEqual(graph.commit(turn(0)).rule_effects, [])
        result = graph.commit(turn())
        self.assertEqual(result.rule_effects, [
            {'actor': 'anna', 'field': 'body.stamina', 'before': 70, 'after': 80},
            {'actor': 'node:gem', 'field': 'energy', 'before': 95, 'after': 100},
            {'actor': 'edge:link', 'field': 'loss', 'before': 4, 'after': 0},
            {'actor': 'edge:link', 'field': 'power', 'before': 2, 'after': -2}])
        self.assertEqual(result.snapshot['graph']['edges']['link']['properties']['power'], -2)
        self.assertEqual(result.snapshot['graph']['nodes']['other']['properties']['energy'], 1)
        self.assertEqual(graph.snapshot['graph']['nodes']['gem']['properties']['energy'], 95)
        self.assertEqual([e['actor'] for e in result.commit(turn()).rule_effects], ['anna'])
        extra = graph_pack()
        extra['id'] = 'drain'
        extra['rules'].pop()
        extra['rules'][0]['effects'][0]['value'] = -8
        for packs in ([extra, graph_pack()], [graph_pack(), extra]):
            snapshot = graph.snapshot
            snapshot['rulesets'] = packs
            effects = rules.settle(snapshot, 5, {})
            self.assertEqual(effects[0]['after'], 97)  # 95 + 10 - 8, not 100 - 8.

    def test_graph_write_conflict(self):
        world = WorldGraph({**self.start(), 'rulesets': [graph_pack()], 'graph': magic()})
        for edits in [{'property_edits': {'edge:link': {'loss': 42}}}, {'nodes': magic()['nodes']}]:
            with self.assertRaisesRegex(ValueError, '重复修改'):
                world.commit(turn(graph=edits))
        data = magic()
        data['projections'] = {'mana': {'edges': ['graph.Charge']}}
        data['rules'] = {'charge': {'kind': 'adjust', 'field': 'energy', 'per_minute': 2,
                                    'source': 'character:anna', 'target': 'graph.Crystal', 'reach': 1, 'projection': 'mana'}}
        with self.assertRaisesRegex(ValueError, '重复修改'):
            WorldGraph({**world.snapshot, 'graph': data}).commit(turn())

    def test_registry_and_graph_selectors_are_distinct(self):
        config = setting.story(setting.DEFAULT).model_copy(deep=True)
        config.content.append('magic')
        with patch.object(setting, 'story', return_value=config):
            data = self.start()
        pack = graph_pack()
        node, edge = pack['rules']
        node['select']['type'] = 'magic.Crystal'
        node['effects'][0]['value'] = 10
        edge['select']['type'] = 'magic.Channel'
        edge['effects'] = [{'op': 'adjust', 'field': 'rate', 'when': True, 'value': 1}]
        data['rulesets'] = [pack]
        graph = magic()
        graph['nodes']['stone'] = {'type': 'magic.Crystal', 'properties': {'energy': 95}}
        graph['edges']['beam'] = {'type': 'magic.Channel', 'source': 'character:anna', 'target': 'node:stone',
                                  'properties': {'rate': 1}}
        graph['projections'] = {'beam': {'edges': ['magic.Channel']}}
        world = WorldGraph(data).commit(turn(0, graph=graph))
        self.assertEqual(world.distances('beam', 'character:anna', 1), {'character:anna': 0, 'node:stone': 1})
        self.assertEqual(world.commit(turn()).rule_effects, [
            {'actor': 'node:stone', 'field': 'energy', 'before': 95, 'after': 105},
            {'actor': 'edge:beam', 'field': 'rate', 'before': 1, 'after': 2}])

    def test_graph_binding_and_atomic_limits(self):
        data = self.start()
        data.update(graph=magic(), rulesets=[self.pack, graph_pack()])
        for field in ('name', 'lit', 'missing', 'cost', 'enabled', 'source'):
            for read in (True, False):
                bad = deepcopy(data)
                rule = bad['rulesets'][1]['rules'][int(field in ('cost', 'enabled', 'source'))]
                effect = rule['effects'][0]
                effect['when'] = False
                effect.update({'value': {'get': 'properties.' + field}} if read else {'field': field})
                with self.subTest(field=field, read=read), self.assertRaisesRegex(ValueError, rf'\.{field}\b'):
                    rules.settle(bad, 5, {})
                self.assertEqual(stamina(bad), 60)
        for old in (True, 1.0, None, rulebook.LIMIT + 1, -rulebook.LIMIT):
            bad = deepcopy(data)
            bad['graph']['edges']['link']['properties']['power'] = old
            with self.subTest(old=old), self.assertRaises(ValueError):
                rules.settle(bad, 5, {})
            self.assertEqual(bad['graph']['nodes']['gem']['properties']['energy'], 95)
        before = deepcopy(data)
        # 6 nodes per person (including inactive), 6 for the node and 6 for the edge.
        for limit, value in [('MAX_GRAPH_WORK', 23), ('MAX_GRAPH_CHANGES', 3)]:
            with patch.object(rules, limit, value), self.assertRaisesRegex(ValueError, '超限'):
                rules.settle(data, 5, {})
            self.assertEqual(data, before)
        with patch.object(rules, 'MAX_GRAPH_WORK', 24):
            self.assertEqual(len(rules.settle(data, 5, {})), 4)

    def test_graph_budget_counts_each_match_even_when_inactive(self):
        graph = magic()
        graph['nodes']['full'] = deepcopy(graph['nodes']['gem'])
        graph['nodes']['full']['properties']['energy'] = 100
        graph['edges']['link']['enabled'] = False
        data = {**self.start(), 'graph': graph, 'rulesets': [graph_pack()]}
        with patch.object(rules, 'MAX_GRAPH_WORK', 17), self.assertRaisesRegex(ValueError, '计算量'):
            rules.settle(data, 5, {})
        with patch.object(rules, 'MAX_GRAPH_WORK', 18):
            effects = rules.settle(data, 5, {})
        self.assertEqual([e['actor'] for e in effects], ['node:gem', 'edge:link', 'edge:link'])
        self.assertIs(graph['edges']['link']['enabled'], False)

    def test_component_selection_and_optional_body(self):
        pack = graph_pack()
        pack['rules'].pop()
        rule = pack['rules'][0]
        rule['select'] = {'kind': 'component', 'type': 'local.Caster'}
        rule['effects'][0].update(field='mana', when=True)
        schema = Draft202012Validator(rulebook.schema())
        schema.validate(pack)
        definitions = {
            'types': {'local.Charge': {'base': 'core.Integer', 'max': 12},
                      'local.Fixed': {'base': 'core.Integer', 'operations': []}},
            'properties': {'local.power': {'type': 'local.Charge', 'label': '魔力'},
                           'local.speed': {'type': 'local.Fixed', 'label': '速率'}},
            'components': {'local.Caster': {'properties': {'mana': 'local.power', 'rate': 'local.speed'}}}}
        data = self.start()
        data['characters']['anna']['capabilities'].remove('biology.Body')
        del data['characters']['anna']['body']
        data['rulesets'].append(pack)
        owner = 'character:anna'
        components = {owner: {'local.Caster': {'mana': 7, 'rate': 2}}}
        world = WorldGraph(data).commit(turn(definitions=definitions, components=components))
        self.assertEqual(world.rule_effects, [])
        result = world.commit(turn())
        self.assertEqual(result.rule_effects, [{'actor': owner, 'field': 'local.Caster.mana', 'before': 7, 'after': 12}])
        self.assertNotIn('body', result.snapshot['characters']['anna'])
        self.assertEqual(result.snapshot['components'][owner]['local.Caster']['mana'], 12)
        self.assertIn(('components', owner), result.dirty)
        with self.assertRaisesRegex(ValueError, '结算'):
            world.commit(turn(components=components))
        rule['effects'][0].update(field='rate', when=False)
        with self.assertRaisesRegex(ValueError, '增减'):
            rules.settle({**world.snapshot, 'rulesets': [pack]}, 1, {})
        for bad in ('local.power', 'bad-key'):
            rule['effects'][0]['field'] = bad
            self.assertFalse(schema.is_valid(pack))
            with self.assertRaises(ValueError):
                rulebook.validate_pack(pack)

    def test_qualified_graph_and_component_share_budget(self):
        graph = magic()
        graph['node_types']['graph.Crystal']['fields']['energy']['type'] = 'magic.Charge'
        pack = graph_pack()
        pack['rules'][1] = {**pack['rules'][0], 'id': 'other', 'select': {'kind': 'component', 'type': 'magic.Caster'}}
        data = self.start()
        data.update(graph=graph, rulesets=[pack], components={'node:gem': {'magic.Caster': {'energy': 1, 'rate': 2}}})
        TypeRegistry(data['definitions']).declare({
            'types': {'magic.Charge': {'base': 'core.Integer', 'max': 99, 'operations': ['increase', 'decrease']}},
            'properties': {'magic.power': {'type': 'magic.Charge', 'label': '能量'},
                           'magic.rate': {'type': 'core.Integer', 'label': '速率'}},
            'components': {'magic.Caster': {'properties': {'energy': 'magic.power', 'rate': 'magic.rate'}}},
        }, 'magic')
        data = state.normalize(data)
        before = deepcopy(data)
        with patch.object(rules, 'MAX_GRAPH_WORK', 11), self.assertRaisesRegex(ValueError, '计算量'):
            rules.settle(data, 5, {})
        self.assertEqual(data, before)
        self.assertEqual(rules.settle(data, 5, {}), [
            {'actor': 'node:gem', 'field': 'energy', 'before': 95, 'after': 99},
            {'actor': 'node:gem', 'field': 'magic.Caster.energy', 'before': 1, 'after': 11}])

    def test_graph_timeline(self):
        db = self.database()
        data = self.start()
        data.update(graph=magic(), rulesets=[graph_pack()])
        with db:
            tree.start(db, data)
            reader = tree.reader(db, 0)
            preview = reader.preview(turn())
            with patch.object(type(reader), 'full', side_effect=AssertionError('unnecessary full scan')):
                head = tree.play(db, turn())
                self.assertEqual(tree.window(db, head)['graph'], preview['graph'])
        self.assertEqual(tree.load(db, 0)['graph']['nodes']['gem']['properties']['energy'], 95)
        self.assertEqual(tree.load(db, head)['graph'], preview['graph'])
        self.assertEqual(preview['graph']['nodes']['gem']['properties']['energy'], 100)
        self.assertEqual(preview['graph']['edges']['link']['properties']['power'], -2)

    def test_composition(self):
        other = {**deepcopy(self.pack), 'id': 'cold', 'requires': {'demo.rest': '1.0.0'}}
        other['rules'][0]['effects'][0].update(when={'op': 'lt', 'args': [{'get': 'room.temperature'}, 0]}, value=-6)
        for packs in [[other], [self.pack] * 2, [other, {**self.pack, 'version': '2.0.0'}],
                      [other, {**self.pack, 'requires': {'cold': '1.0.0'}}]]:
            with self.assertRaises(ValueError):
                rulebook.validate_bundle(packs)
        data = self.start()
        room = data['characters']['anna']['spatial']['scene']
        data['scenes'][room]['environment'] = {'temperature': -5}
        for packs in [[self.pack, other], [other, self.pack]]:
            graph = WorldGraph({**data, 'rulesets': packs})
            # +50 -6 = +44. Clamp once after summation, not after each rule.
            self.assertEqual(stamina(graph.commit(turn(25)).snapshot), 100)
            self.assertEqual(stamina(graph.commit(turn(1)).snapshot), 56)
        data['scenes'][room]['environment'] = None
        self.assertEqual(stamina(WorldGraph({**data, 'rulesets': packs}).commit(turn(1)).snapshot), 62)

    def start(self):
        data = state.initial('初遇', seed=1)
        data['characters']['anna']['posture'] = 'lying'
        data['characters']['anna']['body']['stamina']['current'] = 60
        return {**data, 'rulesets': [self.pack]}

    def test_atomic_and_pre_turn(self):
        graph = WorldGraph(self.start())
        result = graph.commit(turn(changes={'characters': {'anna': {'posture': 'standing'}}}))
        self.assertEqual(result.rule_effects, [{'actor': 'anna', 'field': 'body.stamina',
                                                'before': 60, 'after': 70}])
        self.assertEqual(stamina(result.commit(turn()).snapshot), 70)
        self.assertEqual(stamina(graph.commit(turn(0)).snapshot), 60)
        for bad in [{'rulesets': []}, {'changes': {'rulesets': []}}, {'changes': {'characters': {'anna': {'body': None}}}},
                    {'changes': {'characters': {'anna': {'body': {'stamina': {'current': 80}}}}}}]:
            with self.assertRaises(ValueError):
                graph.commit(turn(**bad))
        self.assertEqual(stamina(graph.snapshot), 60)

    def database(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        return db

    def test_pin_preview_fork_copy_and_interrupt(self):
        db = self.database()
        config = setting.story(setting.DEFAULT).model_copy(deep=True)
        config.content.append('demo')
        with patch.object(setting, 'story', return_value=config):
            start = state.initial('初遇', seed=1)
        self.assertEqual(start['rulesets'], [self.pack])
        self.assertEqual(start['resources']['catalog']['resources']['demo.rest']['data'], self.pack)
        start['characters']['anna']['posture'] = 'lying'
        start['characters']['anna']['body']['stamina']['current'] = 60
        with db:
            tree.start(db, start)
        self.assertNotIn(self.pack, state.initial()['rulesets'])
        with patch.object(setting, 'content', side_effect=ValueError('资源包不存在：demo')):
            with self.assertRaisesRegex(ValueError, '资源包不存在'):
                state.initial()
            view = tree.reader(db, 0)
            self.assertNotIn('rulesets', view.hot)
            self.assertEqual(stamina(view.preview(turn())), 70)
            self.assertEqual(stamina(tree.load(db, 0)), 60)
            with db:
                node = tree.play(db, turn(0, simulation={'schedule': [{'task_id': 'call', 'due_time': 5,
                    'event': {'event_id': 'call', 'event_type': 'observation'}, 'requires_player_decision': True}]}))
                report = {}
                head = tree.play(db, turn(60), report=report)
            self.assertEqual(report['actual_end_time'], 5)
            self.assertEqual(stamina(tree.load(db, head)), 70)
            with db:
                tree.mark(db, 'other', node, branch=True)
                fork = tree.play(db, turn(1))
            self.assertEqual(stamina(tree.load(db, fork)), 62)
            dest = self.database()
            tree.export(db, dest, head)
            self.assertEqual(stamina(tree.load(dest, tree.play(dest, turn(2)))), 74)

    def test_offscreen_visitor_without_full_history(self):
        data = self.start()
        guest = SimpleNamespace(who='anna', alias='guest', mode='travel', source='source',
                                memories=False, relationship=False, item=[])
        db = self.database()
        with db:
            tree.start(db, data)
            tree.append(db, visits.arrive(data, data, 0, guest))
            node = tree.play(db, turn(0, routes={'guest': ['cafe']},
                                      changes={'characters': {'guest': {'posture': 'lying'}}}))
            view = tree.reader(db, node)
            self.assertNotIn('guest', view.window(context=True)['characters'])
            with patch.object(type(view), 'full', side_effect=AssertionError('unnecessary full scan')):
                head = tree.play(db, turn(3))
            result = tree.load(db, head)
            self.assertEqual(result['characters']['guest']['body']['stamina']['current'], 66)
            self.assertNotIn('guest', tree.window(db, head, context=True)['characters'])

    def test_snapshot_requires_rule_and_type_tables(self):
        for key in ('rulesets', 'definitions', 'graph', 'components'):
            data = self.start()
            del data[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                state.normalize(data)
