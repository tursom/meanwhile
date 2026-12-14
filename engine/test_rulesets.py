"""The runtime consumes portable JSON only, not authoring code."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

import rule_ir
import rules_runtime
import setting
import state
import timeline as tree
import visits
from worldgraph import WorldGraph


def turn(minutes=5, **extra):
    return {'minutes': minutes, 'input': '等一会儿', 'narration': '钟表滴答。', **extra}


def stamina(data):
    return data['characters']['anna']['body']['stamina']['current']


class RuleTest(unittest.TestCase):
    def setUp(self):
        self.pack, = setting.load_rulesets(['demo.rest'])

    def test_vectors(self):
        vectors = json.loads((setting.ROOT / 'examples/rules-v1.vectors.json').read_text())
        schema = rule_ir.schema()
        Draft202012Validator.check_schema(schema)
        packs = setting.load_rulesets(vectors['packages'])
        for pack in packs:
            Draft202012Validator(schema).validate(pack)
            self.assertEqual(pack['ir'], vectors['ir'])
        self.assertEqual(rules_runtime.manifest(packs), vectors['manifest'])
        for case in vectors['cases']:
            bindings = {**vectors['bindings'], **case['override']}
            with self.subTest(case=case):
                if 'error' in case:
                    with self.assertRaisesRegex(ValueError, '溢出'):
                        rules_runtime.evaluate(packs, bindings)
                else:
                    self.assertEqual(rules_runtime.evaluate(packs, bindings), case['changes'])

    def test_invalid_ir(self):
        expr = 1
        for _ in range(rule_ir.MAX_DEPTH):
            expr = {'op': 'add', 'args': [expr, 1]}
        for bad in [{'field': 'cash'}, {'field': 'body.stamina.capacity'}, {'op': 'python'},
                    {'value': {'get': 'person.profile.identity'}}, {'when': 1}, {'value': True},
                    {'value': 1.0}, {'value': expr}, {'value': rule_ir.LIMIT + 1},
                    {'value': {'op': 'mul', 'args': [True, 2]}}, {'when': {'op': 'lt', 'args': [1]}},
                    {'when': {'op': 'eq', 'args': [True, 1]}}, {'script': 'pass'}]:
            pack = deepcopy(self.pack)
            pack['rules'][0]['effects'][0].update(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rule_ir.validate_pack(pack)
        for bad in [{'ir': 'story.rules/2'}, {'id': '../outside'}, {'rules': self.pack['rules'] * 2}]:
            with self.assertRaises(ValueError):
                rule_ir.validate_pack({**self.pack, **bad})
        with self.assertRaisesRegex(ValueError, '重复'):
            rule_ir.parse(b'{"ir":1,"ir":2}')
        with self.assertRaises(ValueError):
            setting.load_rulesets(['../test'])

    def test_composition(self):
        other = {**deepcopy(self.pack), 'id': 'cold', 'requires': {'demo.rest': '1.0.0'}}
        other['rules'][0]['effects'][0].update(when={'op': 'lt', 'args': [{'get': 'room.temperature'}, 0]}, value=-6)
        for packs in [[other], [self.pack] * 2, [other, {**self.pack, 'version': '2.0.0'}],
                      [other, {**self.pack, 'requires': {'cold': '1.0.0'}}]]:
            with self.assertRaises(ValueError):
                rule_ir.validate_bundle(packs)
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
        self.assertEqual(result.rule_effects, [{'actor': 'anna', 'field': 'body.stamina.current',
                                                'before': 60, 'after': 70}])
        self.assertEqual(stamina(result.commit(turn()).snapshot), 70)
        self.assertEqual(stamina(graph.commit(turn(0)).snapshot), 60)
        for bad in [{'rulesets': []}, {'changes': {'rulesets': []}},
                    {'changes': {'characters': {'anna': {'body': {'stamina': {'current': 80}}}}}}]:
            with self.assertRaises(ValueError):
                graph.commit(turn(**bad))
        self.assertEqual(stamina(graph.snapshot), 60)

    def database(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        tree.schema(db)
        return db

    def test_pin_preview_fork_copy_and_interrupt(self):
        db = self.database()
        with TemporaryDirectory() as folder, patch.object(setting, 'RULESETS', Path(folder)):
            path = Path(folder, 'demo.rest.ir.json')
            path.write_text(json.dumps(self.pack))
            config = setting.story(setting.DEFAULT).model_copy(update={'rulesets': ['demo.rest']})
            with patch.object(setting, 'story', return_value=config):
                start = state.initial('初遇', seed=1)
                self.assertEqual(start['rulesets'], [self.pack])
                start['characters']['anna']['posture'] = 'lying'
                start['characters']['anna']['body']['stamina']['current'] = 60
                with db:
                    tree.start(db, start)
                path.unlink()
                with self.assertRaises(ValueError):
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

    def test_legacy(self):
        data = self.start()
        del data['rulesets']
        self.assertEqual(stamina(state.advance(state.normalize(data), turn())), 60)
