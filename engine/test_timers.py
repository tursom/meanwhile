"""Delayed property operations in memory and through the partitioned timeline."""

from copy import deepcopy
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

import blocks
from contracts import default_rules
import setting
from state import advance, initial, normalize
from story_sdk import Component, Event, RuleSet
from test_blocks import large_world, turn
from test_property_lifecycle import timed
from test_type_modules import battery, local, with_battery
from test_worldgraph import charged
from native_db import temporary
import timeline as tree
from worldgraph import WorldGraph


def task(owner='node:gem', field='energy', op='increase', value=2, after=5, **kwargs):
    return dict(owner=owner, field=field, op=op, value=value, after=after, **kwargs)


def charge(**kwargs):
    return task('character:tursom', 'charge', component='local.Battery', **kwargs)


def graph():
    data = charged()
    data['rules'] = {}
    return data


class TimerTest(unittest.TestCase):
    def test_deadline_and_order(self):
        draft = turn(3, graph=graph(), timers={
            'later': task(op='decrease', value=4, after=6), 'first': task(op='set', value=40),
            'flow': task('edge:fast', 'rate', 'increase', 3),
            'name': task('edge:sense', 'name', 'set', '低鸣'),
            'flag': task(field='active', op='set', value=False)})
        Draft202012Validator(default_rules().schema('turn')).validate(draft)
        saved = advance(initial(story_id='herbalist'), draft)
        Draft202012Validator(default_rules().schema('snapshot')).validate(saved)
        self.assertEqual(saved['turn']['timers']['first']['after'], 5)
        self.assertEqual(saved['timers']['first']['due'], 8)
        self.assertNotIn('after', saved['timers']['first'])
        before = advance(saved, turn(4))
        self.assertEqual(before['timers'], saved['timers'])
        self.assertEqual(before['graph']['nodes']['gem']['properties']['energy'], 15)
        result = WorldGraph(before).commit(turn(60000))
        self.assertIn(('graph', 'edges', 'fast'), result.dirty)
        self.assertIn(('graph', 'nodes', 'gem'), result.dirty)
        self.assertEqual(result.snapshot['timers'], {})
        final = advance(result.snapshot, turn(1))['graph']
        self.assertEqual(final['nodes']['gem']['properties'], {'energy': 36, 'balance': -5, 'active': False})
        self.assertEqual(final['edges']['fast']['properties']['rate'], 103)
        self.assertEqual(final['edges']['sense']['properties']['name'], '低鸣')

    def test_invalid_and_restricted(self):
        defs = local()
        defs['types']['local.Energy']['operations'] = ['decrease']
        saved = advance(initial(), turn(0, definitions=defs, components=battery(5)))
        for bad in [charge(), charge(op='set'), charge(op='decrease', value=True),
                    charge(op='decrease', value=0), charge(op='decrease', value=6),
                    charge(op='decrease', after=0), task('character:anna', 'pose', 'set', '起身'),
                    task('character:tursom', 'cash'), task('node:missing'), task('world', 'day')]:
            with self.subTest(task=bad), self.assertRaises(ValueError):
                advance(saved, turn(0, timers={'bad': bad}))
        for extra in [{'changes': {'timers': {}}}, {'timers': {'missing': None}},
                      {'timers': {'bad.id': charge(op='decrease')}}]:
            with self.assertRaises(ValueError):
                advance(saved, turn(0, **extra))
        ok = advance(saved, turn(0, timers={'ok': charge(op='decrease')}))
        self.assertEqual(advance(ok, turn(5))['components'], with_battery(ok, 3))
        forged = deepcopy(ok)
        forged['timers']['ok']['op'] = 'set'
        with self.assertRaises(ValueError):
            normalize(forged)

    def test_conflict_and_cancel_at_deadline(self):
        saved = advance(initial(story_id='herbalist'), turn(0, graph=graph(), timers={'tick': task()}))
        for draft in [turn(0, timers={'tick': task(after=9)}), turn(0, timers={'other': task()}),
                      turn(5, graph={'property_edits': {'node:gem': {'energy': 23}}}),
                      turn(5, graph={'nodes': graph()['nodes']})]:
            with self.assertRaises(ValueError):
                advance(saved, draft)
        updated = advance(saved, turn(1, graph={'property_edits': {'node:gem': {'energy': 99}}}))
        with self.assertRaises(ValueError):
            advance(updated, turn(4))
        cancelled = advance(updated, turn(4, timers={'tick': None}))
        self.assertFalse(cancelled['timers'])
        self.assertEqual(cancelled['graph']['nodes']['gem']['properties']['energy'], 99)
        self.assertIn('tick', updated['timers'])

    def test_graph_permissions_and_retyping(self):
        data = graph()
        data['node_types']['graph.Crystal']['fields']['energy']['type'] = 'local.OneWay'
        data['edge_types']['graph.Charge']['fields']['rate']['type'] = 'local.OneWay'
        defs = {'types': {'local.OneWay': {'base': 'core.Integer', 'operations': ['increase']}}}
        saved = advance(initial(story_id='herbalist'), turn(0, definitions=defs, graph=data))
        for owner, field in [('node:gem', 'energy'), ('edge:fast', 'rate')]:
            for op in ('set', 'decrease'):
                with self.subTest(owner=owner, op=op), self.assertRaises(ValueError):
                    advance(saved, turn(0, timers={'bad': task(owner, field, op)}))
        scheduled = advance(saved, turn(0, timers={'pulse': task(), 'flow': task('edge:fast', 'rate')}))
        replacement = {'edge_types': {'graph.Other': data['edge_types']['graph.Charge']},
                       'edges': {'fast': {**data['edges']['fast'], 'type': 'graph.Other'}}}
        self.assertEqual(set(advance(scheduled, turn(1, graph=replacement))['timers']), {'pulse'})

    def test_automatic_writes_conflict(self):
        saved = advance(initial(story_id='herbalist'), turn(0, graph=charged(), timers={'tick': task()}))
        with self.assertRaisesRegex(ValueError, '冲突'):
            advance(saved, turn(5))
        data = advance(initial(), turn(0, definitions=local(), components=battery(5), timers={'tick': charge()}))
        for change in (battery(4), {'character:tursom': {'local.Battery': None}}):
            with self.assertRaisesRegex(ValueError, '冲突'):
                advance(data, turn(5, components=change))
        rules = RuleSet('example', '1.0.0')

        @rules.on(Event.TimeElapsed)
        def recover(ctx):
            ctx.select(Component('local.Battery')).prop('charge').increase(ctx.minutes)

        data['rulesets'] = [rules.compile()]
        with self.assertRaisesRegex(ValueError, '冲突'):
            advance(data, turn(5))

    def test_deletion_gc_and_reuse(self):
        tasks = {'gem': task(), 'flow': task('edge:fast', 'rate')}
        start = initial(story_id='herbalist')
        saved = advance(start, turn(0, graph=graph(), timers=tasks))
        deleted = advance(saved, turn(1, graph={'nodes': {'gem': None},
                                                'edges': dict.fromkeys(graph()['edges'])}))
        self.assertFalse(deleted['timers'])
        restored = advance(deleted, turn(0, graph=graph()))
        self.assertEqual(advance(restored, turn(5))['graph'], saved['graph'])
        transient = graph()
        transient['nodes']['gem']['lifecycle'] = {'policy': 'temporary', 'turns': 1}
        gc = advance(start, turn(0, graph=transient, timers=tasks))
        self.assertFalse(advance(gc, turn(1))['timers'])
        data = advance(initial(), turn(0, definitions=local(), components=battery(5), timers={'tick': charge()}))
        detached = advance(data, turn(1, components={'character:tursom': {'local.Battery': None}}))
        self.assertFalse(detached['timers'])

    def test_reference_set_and_target_expiry(self):
        from test_reference_values import DEFS, holder
        def assign(value):
            return task('world', 'token', 'set', value, component='local.Holder')
        saved = advance(initial(), turn(0, definitions=DEFS, components={'world': holder('suitcase')},
                                       changes={'items': {'ticket': {'name': '票', 'lifecycle': {
                                           'policy': 'temporary', 'turns': 1}}}}, timers={'use': assign('ticket')}))
        with self.assertRaises(ValueError):
            advance(saved, turn(0, timers={'bad': assign('none'), 'use': None}))
        expired = advance(saved, turn(1))
        self.assertNotIn('ticket', expired['items'])
        self.assertFalse(expired['timers'])
        fired = advance(saved, turn(5))
        self.assertEqual(fired['components']['world'], holder('ticket'))
        self.assertIn('ticket', fired['items'])

    def test_no_spatial(self):
        from test_archetypes import empty_story
        config = empty_story(self, 'signal', [])
        config.cast = {'tursom': 'coast.civic'}
        config.initial_control = 'tursom'
        data = initial(story_id='signal')
        self.assertNotIn('spatial', data['definitions']['stdlib'])
        saved = advance(data, turn(0, definitions=local(), components=battery(5), timers={'tick': charge()}))
        self.assertEqual(advance(saved, turn(5))['components'], battery(7))

    def test_interrupted_jump_uses_actual_endpoint(self):
        from test_simulation import task as interrupt
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, initial())
        tree.play(db, turn(0, definitions=local(), components=battery(5), timers={
            'now': charge(after=3), 'later': charge(after=4)}, simulation={
                'schedule': [interrupt('call', 3, requires_player_decision=True, reason='来电')]}))
        result = tree.load(db, tree.play(db, turn(20, timers={'discard': charge()})))
        self.assertEqual(result['world']['elapsed_minutes'], 3)
        self.assertEqual(result['components'], with_battery(tree.load(db, 0), 7))
        self.assertEqual(set(result['timers']), {'later'})

    def test_remote_scene_component_and_failed_local_turn(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, large_world(40))
        definitions = local()
        definitions['properties']['local.power']['audience'] = 'hidden'
        owner = 'scene:remote'
        tree.play(db, turn(0, definitions=definitions, components={owner: {'local.Battery': {'charge': 10}}}))
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
            first = tree.play(db, turn(0, timers={'tick': {**charge(), 'owner': owner}}))
        after = tree.reader(db, first).preview(turn(5))
        preview = blocks.View(after, db._call('read', node=first, section='private'))
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
            self.assertNotIn('letter_0', preview.window()['items'])
            self.assertEqual(preview.window()['components'][owner]['local.Battery']['charge'], 12)
        with self.assertRaises(ValueError):
            tree.play(db, turn(5, components={owner: {'local.Battery': {'charge': 1}}}))
        self.assertEqual(tree.active(db)[1], first)
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
            fired = tree.play(db, turn(5))
        self.assertEqual(tree.load(db, fired), advance(tree.load(db, first), turn(5)))
        self.assertEqual(tree.load(db, fired)['components'][owner]['local.Battery']['charge'], 12)

    def test_local_preview_replay_fork_and_refresh(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        base = large_world(40)
        tree.start(db, base)
        setup = turn(0, definitions=timed(minutes=8, refresh='write'), components=battery(7),
                     graph={'node_types': graph()['node_types'], 'nodes': graph()['nodes']})
        tree.play(db, setup)
        data = advance(base, setup)
        draft = turn(1, timers={'tick': charge(op='set', value=7), 'pulse': task(), 'later': task(after=15)},
                     schedule=[{'scene': 'remote', 'kind': 'lighting', 'after': 10, 'value': '微亮'}])
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
            first = tree.play(db, draft)
        reader = tree.reader(db, first)
        after = reader.preview(turn(5))
        projected = blocks.View(after, db._call('read', node=first, section='private'))
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
            preview = projected.window()
            self.assertNotIn('letter_0', preview['items'])
            self.assertEqual(set(preview['timers']), {'later'})
            fired = tree.play(db, turn(5))
            end = tree.play(db, turn(5))
        before = advance(data, draft)
        self.assertEqual(reader.full(), before)
        expected = advance(before, turn(5))
        self.assertEqual(tree.load(db, fired), expected)
        self.assertEqual(tree.load(db, end), advance(expected, turn(5)))
        self.assertEqual(tree.load(db, end)['components'], with_battery(base, 7))
        tree.mark(db, 'fork', first, branch=True)
        fork = tree.play(db, turn(5, timers={'pulse': None}))
        self.assertEqual(tree.load(db, fork)['graph']['nodes']['gem']['properties']['energy'], 15)
        self.assertEqual(tree.load(db, fired)['graph']['nodes']['gem']['properties']['energy'], 17)
        self.assertEqual(tree.load(db, first), before)
