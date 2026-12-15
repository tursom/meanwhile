"""Dispatch witnesses are private to one evaluation, not part of a saved outcome."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import generations
import rewriting
import state
from test_nightbus import measure, walk
from test_reference_values import DEFS, link, record
from test_rewriting import pay, turn
from test_scheduling import delayed, graph, light, task
from test_transforms import APPLY, example, stock
import timers
import transforms
from worldgraph import WorldGraph


class Trace:
    def __init__(self):
        self.results = {}
        self.dependencies = {}

    def record(self, phase, key, result, *, dependencies=()):
        path = (phase, key) if isinstance(key, str) else (phase, *key)
        if not all(isinstance(k, str) for k in path) or path in self.results:
            raise AssertionError(path)
        json.dumps([result, dependencies], sort_keys=True, allow_nan=False)
        # Keep the original objects to catch accidental aliasing with the working copy.
        self.results[path] = result
        self.dependencies[path] = dependencies

    def settled(self, phase, turn):
        pass

    def action(self, key):
        return self.results['dispatch', 'action', key]


def run(root, draft):
    trace = Trace()
    result = WorldGraph._from_validated(root).commit(draft, recorder=trace)
    return result._facts, trace


def sample(root, action=APPLY):
    data = deepcopy(root)
    trace = Trace()
    rewriting.Plan(data, None, set(), [], recorder=trace).record(action, at=7)
    return trace


class TrialActions(unittest.TestCase):
    def test_pulse_equal_writes_and_unrelated_edits(self):
        root = state.advance(state.initial(story_id='automatic-door', seed=1), walk('hall', 'nursery', 'skylight'))
        for distance in (6, 12, 18):
            draft = measure('Pulse', 'skylight', distance=distance)
            start = state.advance(root, draft)
            original = deepcopy(start)
            with patch.object(transforms, 'execute', wraps=transforms.execute) as execute:
                result, trace = run(start, draft)
                execute.assert_called_once()
            self.assertEqual(start, original)
            self.assertEqual(result, state.advance(start, draft))
            row = trace.action('read')
            self.assertEqual(row['action']['type'], 'world.Pulse')
            self.assertEqual(row['outcome'], result['turn']['outcomes'][0])
            self.assertEqual(row['outcome']['captured']['red'], str(distance))
            self.assertEqual(row['matches'][0]['type'], 'core.LocatedIn')
            effects = row['outcome']['effects']
            self.assertEqual(len(effects), 4)
            self.assertTrue(all(e['before'] == e['after'] for e in effects))
            deps = trace.dependencies['dispatch', 'action', 'read']
            self.assertIn(('scene:skylight', 'world.Receiver.distance'), deps['writes'])
            _, extra = run(start, dict(draft, changes={'characters': {'passenger': {'pose': '俯身看记录纸'}}}))
            self.assertEqual(trace.results, extra.results)
            patch_receiver = {'scene:skylight': {'world.Receiver': {'distance': distance}}}
            with self.assertRaisesRegex(ValueError, '冲突'):
                run(start, dict(draft, components=patch_receiver))

    def test_order_and_payment_identity_even_when_balances_return(self):
        root = state.initial('春节')
        for who in ('anna', 'tursom'):
            root['characters'][who]['cash'] = 10
        a, b = pay('a', 3), pay('b', 3, 'tursom', 'anna')
        payment = dict(payments=[{'from': 'anna', 'to': 'external', 'amount': 2, 'reason': '服务费'}])
        first, forward = run(root, turn(a, b, **payment))
        second, reverse = run(root, turn(b, a, **payment))
        self.assertEqual(first['characters'], second['characters'])
        self.assertNotEqual(forward.results, reverse.results)
        self.assertEqual(forward.results['dispatch', 'order'], [('a', 1), ('b', 1), ('@payment/0', 1)])
        row = forward.action('@payment/0')
        self.assertEqual(row['ordinal'], 2)
        self.assertEqual(row['outcome']['type'], 'economy.Paid')
        self.assertEqual(row['outcome']['effects'][0]['after'], 8)
        self.assertEqual(row['outcome']['generations'], {'actor': 1})
        first['turn']['outcomes'][-1]['effects'].clear()
        self.assertTrue(row['outcome']['effects'])
        _, empty = run(root, turn())
        self.assertEqual(empty.results['dispatch', 'order'], [])

    def test_timer_order_cancellation_and_restored_values(self):
        root = state.initial('春节')
        root['graph'].update({k: v for k, v in graph().items() if k in ('nodes', 'node_types')})
        root['rewrites'].update(scheduled=['demo.Dim'], transforms={'demo.Dim': {
            'roles': {'gem': 'graph.Crystal'}, 'record': {'type': 'demo.Dimmed'},
            'effects': [{'write': {'owner': 'gem', 'field': 'energy', 'op': 'decrease', 'value': 1}}]}})
        root = state.normalize(root)
        conflict = state.advance(root, turn(minutes=0, timers={'tick': delayed(3), 'up': task(after=1)}))
        with self.assertRaisesRegex(ValueError, '冲突'):
            run(conflict, turn(minutes=8))
        saved, setup = run(root, turn(minutes=0, timers={
            'tick': delayed(3), 'up': task(field='balance', after=1),
            'reset': task(field='balance', op='set', value=-5, after=5)}, schedule=[light(2), light(5, '暗')]))
        self.assertEqual(setup.results['bind', 'timers']['added']['tick']['due'], 3)
        with patch.object(timers, 'settle', wraps=timers.settle) as settle:
            result, trace = run(saved, turn(minutes=8))
            settle.assert_called_once()
        self.assertEqual(result, state.advance(saved, turn(minutes=8)))
        row = trace.action('@timer/tick')
        self.assertEqual(row['action']['id'], 'dim')
        self.assertEqual(row['outcome']['at'], 3)
        self.assertEqual(row['outcome']['effects'][0]['before'], 15)
        batch = trace.results['dispatch', 'timers']
        self.assertEqual([k if named else None for _, named, k in batch['order']], ['up', None, 'tick', None, 'reset'])
        up = trace.results['timer', 'up']['write']
        reset = trace.results['timer', 'reset']['write']
        self.assertNotEqual(up['before'], up['after'])
        self.assertEqual((up['before'], up['after']), (reset['after'], reset['before']))
        self.assertEqual(trace.results['scene_task', '1']['write']['after'], '暗')
        other, cancelled = run(saved, turn(minutes=8, timers={'up': None}))
        self.assertEqual(other['graph'], result['graph'])
        self.assertEqual(cancelled.results['dispatch', 'timers']['cancelled'], ['up'])
        self.assertNotEqual(trace.results, cancelled.results)

    def test_builtin_edge_identity(self):
        root = state.initial('春节')
        root['rewrites']['transforms']['demo.Inspect'] = {
            'roles': {'a': 'core.Scene', 'b': 'core.Scene'}, 'effects': [],
            'require': [{'edge': {'type': 'core.Passage', 'source': 'a', 'target': 'b'}}],
            'record': {'type': 'demo.Inspected'}}
        action = dict(id='inspect', type='demo.Inspect', params={}, roles={'a': 'scene:bedroom', 'b': 'scene:living_room'})
        first = sample(root, action).action('inspect')
        self.assertEqual(first['matches'][0]['ref'], 'passage:bedroom_door')
        root['generations']['passage:bedroom_door'] += 1
        second = sample(root, action).action('inspect')
        self.assertEqual(first['outcome'], second['outcome'])
        self.assertNotEqual(first, second)

    def test_captured_reference_binds_its_own_generation(self):
        root = state.advance(state.initial(), turn(definitions=DEFS, graph={
            'nodes': {'log': record('suitcase')}, 'edges': {'entry': link('suitcase')}}))
        root['rewrites']['transforms']['demo.Inspect'] = {
            'roles': {'actor': 'core.Character', 'log': 'local.Record'}, 'effects': [],
            'require': [{'edge': {'type': 'local.Link', 'source': 'actor', 'target': 'log', 'bind': 'entry'}}],
            'record': {'type': 'demo.Inspected', 'capture': ['entry.token']}}
        action = dict(id='read', type='demo.Inspect', params={}, roles={'actor': 'character:anna', 'log': 'node:log'})
        first = sample(root, action).action('read')
        root['generations']['item:suitcase'] += 1
        other = sample(root, action).action('read')
        self.assertEqual(first['outcome'], other['outcome'])
        self.assertNotEqual(first['references'], other['references'])

    def test_equal_door_assignment_and_manual_override_are_distinct(self):
        root = state.initial('春节')
        door = dict(id='door', type='spatial.SetDoor', roles={'actor': 'character:anna'},
                    params={'passage': 'bedroom_door', 'door': 'open'})
        draft = turn(door, changes={'passages': {'bedroom_door': {'door': 'open'}}})
        _, plain = run(root, turn(door))
        result, extra = run(root, draft)
        self.assertEqual(result, state.advance(root, draft))
        self.assertEqual(plain.action('door')['outcome']['effects'], [])
        self.assertEqual(plain.action('door'), extra.action('door'))
        self.assertEqual(plain.results['dispatch', 'overrides'], [])
        self.assertEqual(extra.results['dispatch', 'overrides'], [('passage:bedroom_door', 'door')])

    def test_departure_prunes_future_scene_task_without_freezing_pose(self):
        pose = dict(light(), kind='pose', target='anna', value='站起')
        saved, setup = run(state.initial('春节'), turn(minutes=0, schedule=[pose]))
        self.assertEqual(setup.results['apply_edits', 'schedule']['added'], saved['pending'])
        draft = turn(routes={'anna': ['living_room']})
        _, first = run(saved, draft)
        _, second = run(saved, dict(draft, changes={'characters': {'anna': {'pose': '在客厅读书'}}}))
        self.assertEqual(first.results['apply_edits', 'schedule']['pruned'], [(5, ('character:anna', 'pose'))])
        self.assertEqual(first.results, second.results)


class TransformWitnesses(unittest.TestCase):
    def setUp(self):
        self.data = example()
        self.data.update(turn={}, generations=dict.fromkeys(dict(generations.identities(self.data)), 1))
        self.plan = self.data['rewrites']['transforms']['care.ApplyDrops']

    def test_distinct_calls_with_the_same_outcome(self):
        self.data['rewrites']['transforms']['care.Alternate'] = deepcopy(self.plan)
        first = sample(self.data).action(APPLY['id'])
        second = sample(self.data, dict(APPLY, type='care.Alternate')).action(APPLY['id'])
        self.assertEqual(first['outcome'], second['outcome'])
        self.assertNotEqual(first, second)

    def test_match_and_generation_even_without_capture_or_bind(self):
        edge = self.plan['require'][1]['edge']
        self.plan['record']['capture'] = []
        for bind in (True, False):
            if not bind:
                del edge['bind']
            before = sample(self.data).action(APPLY['id'])
            self.data['generations']['edge:mount'] += 1
            after = sample(self.data).action(APPLY['id'])
            self.assertEqual(before['outcome'], after['outcome'])
            self.assertNotEqual(before, after)
            self.assertEqual(after['matches'][1]['ref'], 'edge:mount')
            self.assertEqual(after['matches'][1]['count'], 1)
        edges = self.data['graph']['edges']
        edges['other'] = edges.pop('mount')
        self.data['generations']['edge:other'] = self.data['generations']['edge:mount']
        self.assertNotEqual(after, sample(self.data).action(APPLY['id']))

    def test_unique_property_predicate_not_all_candidate_values(self):
        match = {'type': 'care.Link', 'source': 'eye', 'target': 'batch', 'properties': {'level': 8}}
        self.plan['require'].append({'edge': match})
        edges = self.data['graph']['edges']
        for name, level in [('hit', 8), ('other', 9)]:
            edges[name] = dict(type='care.Link', source='node:eye_a', target='node:lot_a', properties={'level': level})
            self.data['generations']['edge:' + name] = 1
        first = sample(self.data)
        predicate = first.dependencies['dispatch', 'action', APPLY['id']]['predicates'][-1]
        self.assertEqual(predicate['properties'], {'level': 8})
        self.assertEqual(predicate['exactly'], 1)
        edges['other']['properties']['level'] = 10
        self.assertEqual(first.results, sample(self.data).results)
        edges['other']['properties']['level'] = 8
        with self.assertRaisesRegex(ValueError, '唯一匹配'):
            sample(self.data)

    def test_ledger_absence_identity_and_capacity_dependency(self):
        edges = self.data['graph']['edges']
        edges['other'] = stock('EyeStock', 'node:eye_a', 8, 'node:lot_b')
        self.data['generations']['edge:other'] = 1
        before = sample(self.data)
        row = before.action(APPLY['id'])
        self.assertEqual(row['cells'][1]['count'], 0)
        self.assertTrue(any('before' not in edit for edit in row['structure']))
        edges['other']['properties']['amount'] = 9
        after = sample(self.data)
        self.assertEqual(before.results, after.results)
        self.assertNotEqual(before.dependencies, after.dependencies)
        self.data['generations']['node:eye_a'] += 1
        self.assertNotEqual(after.results, sample(self.data).results)
