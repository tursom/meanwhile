"""Exercise deadline semantics against both in-memory turns and persisted slices."""

from copy import deepcopy
import unittest
from unittest.mock import patch

import blocks
import state
from native_db import temporary
import timeline as tree
import type_modules
from story_sdk import Component, Event, RuleSet
from test_blocks import large_world, turn
from test_type_modules import battery, local, with_battery
from type_system.registry import Package, TypeRegistry
from type_system.sdk import Module
from worldgraph import WorldGraph


def timed(**policy):
    data = local()
    data['properties']['local.power']['lifecycle'] = {'on_expire': {'reset': 0}, **policy}
    return data


class TestPropertyLife(unittest.TestCase):
    def setUp(self):
        self.db = temporary()
        self.addCleanup(self.db.close)
        tree.schema(self.db)

    def test_remote_native_and_inline_expiry_without_history_rewrites(self):
        data = large_world(0)
        for actor in data['characters'].values():
            actor['gaze'] = None
        person = data['characters']['anna']
        person['spatial'] = {'scene': 'remote'}
        person['intimacy'] = {'willingness': 'willing', 'extensions': {
            'temp': {'type': 'core.Integer', 'label': '临时值', 'value': 2, 'remaining_minutes': 4}}}
        data = state.normalize(data)
        tree.start(self.db, data)
        start = tree.reader(self.db, 0)
        self.assertNotIn('anna', start.window()['characters'])
        self.assertEqual(start.hot['tracking']['expiry']['characters/anna'],
                         {'intimacy.extensions.temp': 4, 'intimacy.willingness': 1})
        self.assertNotIn('$pulse', start.hot)
        with patch.object(blocks.View, 'full', side_effect=AssertionError('global read')):
            one = tree.play(self.db, turn(1))
            two = tree.play(self.db, turn(3))
            self.assertEqual(start.root, tree.reader(self.db, 0).root)
            self.assertNotIn('characters/anna', tree.reader(self.db, two).hot['tracking']['expiry'])
            remote = tree.window(self.db, one, 'anna')['characters']['anna']['intimacy']
            self.assertIsNone(remote['willingness'])
            self.assertEqual(remote['extensions']['temp']['remaining_minutes'], 3)
        expected = state.advance(data, turn(1))
        self.assertEqual(tree.load(self.db, one), expected)
        self.assertEqual(tree.load(self.db, two), state.advance(expected, turn(3)))
        self.assertEqual(start.full(), data)

    def test_clock_not_input_strings_or_management_steps(self):
        initial = state.initial()
        draft = turn(0, changes={'characters': {'anna': {'intimacy': {'willingness': 'willing'}}}})
        data = state.advance(initial, draft)
        managed = state.switch_control(data, 'anna')
        self.assertEqual(managed['tracking'], data['tracking'])
        tree.start(self.db, initial)
        self.assertEqual(tree.load(self.db, tree.play(self.db, draft)), data)
        tree.append(self.db, managed)
        view = tree.reader(self.db, 2)
        self.assertEqual(view.full(), managed)
        self.assertEqual(view.preview(turn(500))['characters']['anna']['intimacy']['willingness'], 'willing')
        draft = turn(0, input='[切换控制]', definitions=local())
        result = tree.load(self.db, tree.play(self.db, draft))
        self.assertEqual(result, WorldGraph(managed).commit(draft).snapshot)
        self.assertIsNone(result['characters']['anna']['intimacy']['willingness'])
        self.assertEqual(result['tracking']['turn'], 2)

    def test_conditional_native_values(self):
        for value in ('unsure', 'unwilling', 'pause', None):
            data = state.initial()
            for choice in ('willing', value):
                data = state.advance(data, turn(0, changes={'characters': {'anna': {'intimacy': {'willingness': choice}}}}))
            self.assertFalse(data['tracking']['expiry'])
            self.assertEqual(state.advance(data, turn(0))['characters']['anna']['intimacy']['willingness'], value)

    def test_component_refresh_branch_and_undo(self):
        base = state.initial()
        tree.start(self.db, base)
        first = tree.play(self.db, turn(0, definitions=timed(turns=2), components=battery(7)))
        second = tree.play(self.db, turn(0, components=battery(7)))
        after = tree.play(self.db, turn(0))
        self.assertEqual(tree.load(self.db, after)['components'], with_battery(base, 7))
        last = tree.play(self.db, turn(0))
        self.assertEqual(tree.load(self.db, last)['components'], with_battery(base, 0))
        self.assertFalse(tree.load(self.db, last)['tracking']['expiry'])
        tree.mark(self.db, 'other', first, branch=True)
        tree.play(self.db, turn(0))
        other = tree.play(self.db, turn(0))
        self.assertEqual(tree.load(self.db, other)['components'], with_battery(base, 0))
        tree.checkout(self.db, 'main')
        tree.move(self.db, after)
        tree.move(self.db, second)
        self.assertEqual(tree.position(self.db, 'other')[1], other)
        self.assertEqual(tree.load(self.db, tree.play(self.db, turn(0)))['components'], with_battery(base, 7))

    def test_rule_refresh_and_once(self):
        rules = RuleSet('test', '1.0.0')

        @rules.on(Event.TimeElapsed)
        def charge(ctx):
            ctx.select(Component('local.Battery')).prop('charge').increase(ctx.minutes)

        for refresh, expected in [('write', 6), ('once', 0)]:
            data = state.initial()
            data['rulesets'] = [rules.compile()]
            data = state.advance(data, turn(0, definitions=timed(turns=2, refresh=refresh), components=battery(5)))
            data = state.advance(data, turn(1))
            self.assertEqual(data['components']['character:tursom']['local.Battery']['charge'], 6)
            self.assertEqual(state.advance(data, turn(0))['components'], with_battery(data, expected))

    def test_package_registered_extension_and_graph(self):
        mod = Module('buff', '1.0.0')
        power = mod.property('power', 'core.Integer', '增益', lifecycle={'minutes': 5, 'on_expire': {'reset': 0}})
        mod.node('Crystal', power=power)
        mod.property('pass', 'core.Boolean', '通行', lifecycle={
            'turns': 2, 'when': {'equals': True}, 'on_expire': 'remove'})
        data = state.initial()
        TypeRegistry(data['definitions']).install([Package.model_validate(mod.compile())])
        type_modules.install_graph(data)
        tree.start(self.db, data)
        first = tree.play(self.db, turn(0, graph={'nodes': {'gem': {'type': 'buff.Crystal', 'properties': {'power': 3}}}},
                                        changes={'characters': {'anna': {'extensions': {
                                            'permit': {'property': 'buff.pass', 'value': True}}}}}))
        second = tree.play(self.db, turn(2, changes={'characters': {'anna': {'extensions': {'permit': {'value': True}}}}}))
        self.assertNotEqual(tree.reader(self.db, first).root, tree.reader(self.db, second).root)
        self.assertNotEqual(tree.load(self.db, first)['tracking']['expiry']['characters/anna'],
                            tree.load(self.db, second)['tracking']['expiry']['characters/anna'])
        third = tree.load(self.db, tree.play(self.db, turn(3)))
        self.assertIn('permit', third['characters']['anna']['extensions'])
        self.assertEqual(third['graph']['nodes']['gem']['properties']['power'], 0)
        last = tree.load(self.db, tree.play(self.db, turn(0)))
        self.assertNotIn('permit', last['characters']['anna']['extensions'])
        self.assertFalse(last['tracking']['expiry'])

    def test_invalid_declarations_are_atomic(self):
        base = state.initial()
        original = deepcopy(base)
        for policy in ({}, {'turns': 0}, {'minutes': True}, {'turns': 1, 'minutes': 2},
                       {'turns': 1, 'when': {'equals': False}}, {'minutes': 5, 'on_expire': {'reset': 21}},
                       {'turns': 1, 'on_expire': 'remove'}, {'turns': 1, 'on_expire': 'clear'},
                       {'turns': 1, 'refresh': 'read'}):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                TypeRegistry(base['definitions']).declare(timed(**policy))
        with self.assertRaises(ValueError):
            state.advance(base, turn(0, definitions=timed(turns=2), changes={'characters': {'anna': {'extensions': {
                'charge': {'property': 'local.power', 'value': 8, 'remaining_minutes': 1}}}}}))
        self.assertEqual(base, original)
