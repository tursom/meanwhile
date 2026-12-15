"""Compile author-facing DSL examples against the standalone IR contract."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from domains import rulebook
from story_sdk import RuleSet, Character, Scene, Event, Node, Edge, Component


def op(name, *args):
    return {'op': name, 'args': list(args)}


class StorySDKTest(unittest.TestCase):
    def setUp(self):
        self.rules = RuleSet('demo.rest', version='1.0.0', requires={})

    def test_exact_rest_pack(self):
        @self.rules.on(Event.TimeElapsed)
        def recover(ctx):
            p = ctx.select(Character)
            with ctx.when(p.posture == 'lying'):
                p.prop('body.stamina').increase(ctx.minutes * 2)

        self.assertEqual(self.rules.compile(), {
            'ir': 'story.rules/2', 'id': 'demo.rest', 'version': '1.0.0', 'requires': {},
            'rules': [{
                'id': 'recover', 'on': 'time_elapsed', 'select': 'core.Character',
                'effects': [{
                    'op': 'adjust', 'field': 'body.stamina',
                    'when': {'op': 'eq', 'args': [{'get': 'person.posture'}, 'lying']},
                    'value': {'op': 'mul', 'args': [{'get': 'event.minutes'}, 2]},
                }],
            }],
        })

    def test_graph_properties(self):
        @self.rules.on(Event.TimeElapsed)
        def charge(ctx):
            gem = ctx.select(Node('graph.Crystal'))
            energy = gem.prop('energy')
            with ctx.when(energy < 100):
                energy.increase(gem.prop('rate-1') * ctx.minutes)

        @self.rules.on(Event.TimeElapsed)
        def decay(ctx):
            link = ctx.select(Edge('graph.Charge'))
            link.prop('power').decrease(ctx.min(link.prop('power'), ctx.minutes))

        node, edge = self.rules.compile()['rules']
        minutes = {'get': 'event.minutes'}
        self.assertEqual(node['select'], {'kind': 'node', 'type': 'graph.Crystal'})
        self.assertEqual(node['effects'], [{'op': 'adjust', 'field': 'energy',
            'when': op('lt', {'get': 'properties.energy'}, 100),
            'value': op('mul', {'get': 'properties.rate-1'}, minutes)}])
        self.assertEqual(edge['select'], {'kind': 'edge', 'type': 'graph.Charge'})
        self.assertEqual(edge['effects'], [{'op': 'adjust', 'field': 'power', 'when': True,
            'value': op('sub', 0, op('min', {'get': 'properties.power'}, minutes))}])

    def test_component_aliases(self):
        @self.rules.on(Event.TimeElapsed)
        def recharge(ctx):
            for bad in ('Caster', 'magic.*', 'magic..Caster', 'character:anna'):
                with self.assertRaises(ValueError):
                    ctx.select(Component(bad))
            caster = ctx.select(Component('magic.Caster'))
            with self.assertRaises(ValueError):
                caster.prop('magic.mana')
            with self.assertRaises(ValueError):
                ctx.select(Node('magic.Caster'))
            caster.prop('mana').increase(caster.prop('rate') * ctx.minutes)

        rule, = self.rules.compile()['rules']
        self.assertEqual(rule['select'], {'kind': 'component', 'type': 'magic.Caster'})
        self.assertEqual(rule['effects'], [{'op': 'adjust', 'field': 'mana', 'when': True,
            'value': op('mul', {'get': 'properties.rate'}, {'get': 'event.minutes'})}])

    def test_graph_scope_and_key_validation(self):
        saved = {}

        @self.rules.on(Event.TimeElapsed)
        def first(ctx):
            for bad in (Node('*'), Edge(''), Node('Crystal.X'), Edge('core.LocatedIn'), Node('core.Character'),
                        Node('Crystal'), Edge('Charge'), Node('magic.' + 'A' * 76), Node(None), Edge('node:link'),
                        Node, Edge):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    ctx.select(bad)
            gem = ctx.select(Node('graph.Crystal'))
            for bad in (Character, Edge('graph.Crystal'), Node('graph.Other')):
                with self.assertRaises(ValueError):
                    ctx.select(bad)
            for bad in ('body.satiety', 'properties.energy', '*', 'e' * 49, 0, '__class__', 'a\n'):
                with self.assertRaises(ValueError):
                    gem.prop(bad)
            with self.assertRaises(AttributeError):
                gem.follow('core.LocatedIn', Scene)
            saved['gem'] = gem
            saved['value'] = gem.prop('energy')
            saved['value'].adjust(1)

        @self.rules.on(Event.TimeElapsed)
        def second(ctx):
            field = ctx.select(Edge('graph.Charge')).prop('power')
            with self.assertRaises(ValueError):
                field.adjust(saved['value'])
            with self.assertRaises(ValueError):
                saved['gem'].prop('energy')
            field.adjust(2)

        self.assertEqual(len(self.rules.compile()['rules']), 2)

    def test_nested_conditions_and_room(self):
        @self.rules.on(Event.TimeElapsed, id='weather.cold')
        def weather(ctx):
            p = ctx.select(Character)
            room = p.follow('core.LocatedIn', Scene)
            cold = (room.temperature < 10) | (room.humidity >= 90)
            awake = ~(p.posture != 'standing') & (ctx.minutes > 0)
            with ctx.when(cold):
                with ctx.when(awake):
                    p.prop('body.thermal_comfort').decrease(ctx.minutes)
                p.prop('body.hydration').decrease(1)
            p.prop('body.satiety').adjust(-2)

        rule, = self.rules.compile()['rules']
        self.assertEqual(rule['id'], 'weather.cold')
        cold = op('or', op('lt', {'get': 'room.temperature'}, 10),
                  op('ge', {'get': 'room.humidity'}, 90))
        awake = op('and', op('not', op('ne', {'get': 'person.posture'}, 'standing')),
                   op('gt', {'get': 'event.minutes'}, 0))
        inner, outer, last = rule['effects']
        self.assertEqual(inner['when'], op('and', cold, awake))
        self.assertEqual(inner['value'], op('sub', 0, {'get': 'event.minutes'}))
        self.assertEqual(outer['when'], cold)
        self.assertEqual(outer['value'], op('sub', 0, 1))
        self.assertIs(last['when'], True)
        self.assertEqual(last['value'], -2)

    def test_arithmetic_and_loop_unrolling(self):
        @self.rules.on(Event.TimeElapsed)
        def change(ctx):
            p = ctx.select(Character)
            s = p.prop('body.stamina')
            with ctx.when(s <= s.capacity):
                s.increase(ctx.min(s.capacity - s, ctx.max(0, 2 * ctx.minutes)))
            for i, name in enumerate(('body.health', 'mind.stress', 'intimacy.tension')):
                field = p.prop(name)
                field.adjust(i + (10 - field))
            p.prop('mind.mood').adjust(-ctx.minutes.min(5).max(1))

        first, *loop, last = self.rules.compile()['rules'][0]['effects']
        cap = {'get': 'person.body.stamina.capacity'}
        cur = {'get': 'person.body.stamina'}
        minutes = {'get': 'event.minutes'}
        self.assertEqual(first['when'], op('le', cur, cap))
        self.assertEqual(first['value'], op('min', op('sub', cap, cur),
                                            op('max', 0, op('mul', 2, minutes))))
        self.assertEqual([e['field'] for e in loop],
                         ['body.health', 'mind.stress', 'intimacy.tension'])
        for i, effect in enumerate(loop):
            read = {'get': 'person.' + effect['field']}
            self.assertEqual(effect['value'], op('add', i, op('sub', 10, read)))
        self.assertEqual(last['value'], op('sub', 0, op('max', op('min', minutes, 5), 1)))

    def test_compile_is_repeatable_and_detached(self):
        deps = {'demo.base': '1.0.0'}
        rules = RuleSet('demo.test', '1.0.0', requires=deps)
        deps.clear()
        for key, amount in [('z', 2), ('a', 1)]:
            @rules.on(Event.TimeElapsed, id=key)
            def change(ctx, delta=amount):
                ctx.select(Character).prop('body.sleepiness').increase(delta)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'nested' / 'pack.json'
            first = rules.compile(path)
            data = path.read_bytes()
            self.assertEqual(rulebook.parse(data), first)
            first['requires'].clear()
            first['rules'].clear()
            second = rules.compile(str(path))
            self.assertEqual(path.read_bytes(), data)
            self.assertEqual(second['requires'], {'demo.base': '1.0.0'})
            self.assertEqual([r['id'] for r in second['rules']], ['z', 'a'])
            self.assertEqual([r['effects'][0]['value'] for r in second['rules']], [2, 1])

    def test_writes_and_returns_validator_result(self):
        @self.rules.on(Event.TimeElapsed)
        def rest(ctx):
            ctx.select(Character).prop('body.sleepiness').decrease(1)

        validated = self.rules.compile()
        validated['version'] = '1.0.1'
        with TemporaryDirectory() as tmp, patch.object(rulebook, 'validate_pack', return_value=validated) as check:
            path = Path(tmp) / 'pack.json'
            self.assertIs(self.rules.compile(path), validated)
            check.assert_called_once()
            self.assertEqual(check.call_args.args[0]['version'], '1.0.0')
            data = path.read_bytes()
        self.assertEqual(rulebook.parse(data), validated)

    def test_validation_failure_does_not_write(self):
        @self.rules.on(Event.TimeElapsed)
        def invalid(ctx):
            ctx.select(Character).prop('body.satiety').increase(True)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'out' / 'pack.json'
            with self.assertRaises(ValueError):
                self.rules.compile(path)
            self.assertFalse(path.parent.exists())

    def test_symbolic_truth_is_not_python_truth(self):
        @self.rules.on(Event.TimeElapsed)
        def check(ctx):
            p = ctx.select(Character)
            for value in (p, p.prop('body.health'), ctx.minutes, p.posture == 'lying'):
                with self.assertRaises(TypeError):
                    bool(value)
            with self.assertRaises(TypeError):
                0 < ctx.minutes < 10
            with ctx.when(False):
                p.prop('body.sleepiness').increase(1)

        self.assertIs(self.rules.compile()['rules'][0]['effects'][0]['when'], False)

    def test_invalid_paths_and_literals(self):
        @self.rules.on(Event.TimeElapsed)
        def check(ctx):
            p = ctx.select(Character)
            with self.assertRaises(ValueError):
                ctx.select(Scene)
            with self.assertRaises(ValueError):
                p.follow('LocatedIn', Scene)
            with self.assertRaises(ValueError):
                p.follow('graph.Owns', Scene)
            with self.assertRaises(ValueError):
                p.follow('core.LocatedIn', Character)
            with self.assertRaises(AttributeError):
                p.prop('body.stamina').capacity.increase(1)
            with self.assertRaises(AttributeError):
                p.follow('core.LocatedIn', Scene).temperature.adjust(1)
            with self.assertRaises(AttributeError):
                p.body.stamina.current.increase(1)
            with self.assertRaises(ValueError):
                p.follow('core.LocatedIn', Scene).prop('body.health')
            for bad in (None, '', 'a..b', 'a.b.', 'a-b', 'a' * 49, 'a.' * 8 + 'z', 'a\n', '__dict__',
                        'posture', 'body.stamina.current', 'body.stamina.capacity'):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    p.prop(bad)
            for raw in (None, 1.5, {'get': 'event.minutes'}, p):
                with self.assertRaises(TypeError):
                    p.prop('body.hydration').adjust(raw)
            p.prop('body.hydration').increase(1)

        self.assertEqual(len(self.rules.compile()['rules'][0]['effects']), 1)

    def test_cross_rule_and_expired_symbols(self):
        saved = {}

        @self.rules.on(Event.TimeElapsed)
        def first(ctx):
            p = ctx.select(Character)
            saved.update(p=p, field=p.prop('body.sleepiness'), condition=ctx.minutes > 0, value=ctx.minutes * 2)
            p.prop('body.sleepiness').decrease(1)

        @self.rules.on(Event.TimeElapsed)
        def second(ctx):
            field = ctx.select(Character).prop('body.sleepiness')
            with self.assertRaises(ValueError):
                saved['p'].prop('body.health')
            with self.assertRaises(ValueError):
                field.adjust(saved['value'])
            with self.assertRaises(ValueError):
                field.adjust(ctx.minutes + saved['value'])
            with self.assertRaises(ValueError):
                with ctx.when(saved['condition']):
                    field.adjust(1)
            with self.assertRaises(ValueError):
                saved['field'].increase(1)
            with self.assertRaises(ValueError):
                saved['p'].follow('core.LocatedIn', Scene)
            field.decrease(2)

        pack = self.rules.compile()
        with self.assertRaises(ValueError):
            saved['field'].increase(1)
        self.assertEqual([len(r['effects']) for r in pack['rules']], [1, 1])

    def test_identifier_limits_and_uniqueness(self):
        with self.assertRaises(TypeError):
            self.rules.on(Event.TimeElapsed, rule_id='old')
        for bad in ('', '.a', 'a.', 'a..b', 'a.2b', 'A', 'a-b', 'a' * 65):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    RuleSet(bad, '1.0.0')
                with self.assertRaises(ValueError):
                    self.rules.on(Event.TimeElapsed, id=bad)(lambda ctx: None)
        register = self.rules.on(Event.TimeElapsed, id='a' * 64)
        register(lambda ctx: ctx.select(Character).prop('body.satiety').increase(1))
        with self.assertRaises(ValueError):
            register(lambda ctx: None)
        self.assertEqual(self.rules.compile()['rules'][0]['id'], 'a' * 64)
