"""P0 acceptance: use both an in-memory CAS double and the actual SQLite timeline."""
import sqlite3
import unittest

import timeline as tree
from causality import EventProjector
from constraints import ConstraintEngine
from overlay import Overlay
from simulation import SimulationPipeline, entity_context
from state import initial


def turn(minutes=0, **edits):
    return {'minutes': minutes, 'input': '等待', 'narration': '稍后。', **edits}


def event(key, *specs, **extra):
    return {'event_id': key, 'event_type': 'observation', 'projections_spec': list(specs), **extra}


def task(key, minute, *specs, **extra):
    return {'task_id': key, 'due_time': minute, 'event': event(key, *specs), **extra}


def candidate(key, minute, score=0.8, **extra):
    return {'type': 'director_candidate', 'candidate_id': key, 'subgraph_root_id': 'scene:cafe',
            'next_eval_minute': minute, 'total_score': score, **extra}


def fact(name='open', value=True, **extra):
    return {'type': 'constraint', 'target_id': 'scene:cafe', 'kind': 'HARD', 'granularity': 'point',
            'predicate': name, 'op': 'eq', 'value': value, **extra}


class MockCAS:
    def __init__(self, data):
        self.data = data

    def items(self, root, prefix):
        return ((key, self.data[key]) for key in sorted(self.data) if key.startswith(prefix))

    def get(self, root, key):
        return self.data.get(key)


class Generator:
    def __init__(self, invalid=False):
        self.calls = []
        self.invalid = invalid

    def generate_beat(self, payload):
        self.calls.append(payload)
        events = [event('beat_' + payload['candidate']['candidate_id'])]
        if self.invalid:
            events.append(event('forbidden', actor_ids=['tursom']))
        return {'events': events}


class SimulationTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        tree.schema(self.db)
        tree.start(self.db, initial(seed=5))
        self.db.commit()
        self.pipeline = SimulationPipeline()

    def play(self, minutes=0, **edits):
        with self.db:
            return tree.play(self.db, turn(minutes, **edits))

    def run_to(self, end, generator=None, **kwargs):
        return self.pipeline.execute_turn('main', end, self.db, generator, **kwargs)

    def store(self, node=None):
        view = tree.reader(self.db, tree.active(self.db)[1] if node is None else node)
        return Overlay(None, view.store, view.root)

    def test_nested_scan(self):
        base = MockCAS({'a/b': 1, 'a/d': 2, 'a/z': {'v': [1]}, 'b/e': 4})
        root = Overlay(None, base, 'root')
        root.delete('a/b')
        root.put('a/d', 5)
        root.put('a/c', 3)
        child = root.fork_child()
        child.put('a/b', 8)
        child.delete('a/d')
        child.put('a/a', 1)
        with self.assertRaises(TypeError):
            child.get('a/z')['v'][0] = 0
        self.assertEqual(list(child.scan_prefix('a/')), [('a/a', 1), ('a/b', 8), ('a/c', 3), ('a/z', {'v': (1,)})])
        self.assertEqual(root.get('a/d'), 5)
        child.merge_into_parent()
        self.assertEqual(list(root.scan_prefix('a/')), list(child.scan_prefix('a/')))

    def test_event_replay_same_cas_hash(self):
        store = self.store()
        evt = event('known', fact(), valid_time=0)
        projector = EventProjector()
        projector.project(store, evt, 1)
        root = store.cas_backend.update(store.root_hash, store.edits())
        self.assertFalse(projector.project(store, evt, 5))
        self.assertEqual(store.cas_backend.update(root, store.edits()), root)
        with self.assertRaises(ValueError):
            projector.project(store, {**evt, 'facts': {'changed': True}}, 1)

    def test_retroactive_and_branch(self):
        split = self.play(60)
        future = self.play(simulation={'events': [event('purchase', fact('purchase'), valid_time=22)]})
        with self.assertRaises(ValueError):
            self.play(simulation={'events': [event('fire', fact('open', False, granularity='interval', valid_to=27),
                                                valid_time=20)]})
        self.assertEqual(tree.active(self.db)[1], future)
        self.assertIsNone(self.store(split).get('causal/events/purchase'))
        tree.mark(self.db, 'alternate', split, branch=True)
        branch = self.play(simulation={'events': [event('fire', fact('open', False), valid_time=22)]})
        self.assertEqual(self.store().get('causal/events/fire')['recorded_at'], branch)
        self.assertIsNone(self.store().get('causal/events/purchase'))
        self.assertIsNone(self.store(future).get('causal/events/fire'))

    def test_termination_and_undo(self):
        base = self.play(simulation={'events': [event('open', fact(granularity='persistent'))]})
        self.play(10, simulation={'events': [event('closed', fact('open', False),
            {'type': 'close_persistent', 'target_constraint_id': 'open:c:0'})]})
        history = ConstraintEngine().resolve_effective_constraints(self.store(), 'scene:cafe')
        self.assertEqual(history[0]['valid_to'], 10)
        tree.move(self.db, base)
        self.assertIsNone(ConstraintEngine().resolve_effective_constraints(self.store(), 'scene:cafe')[0]['valid_to'])

    def test_budget_rejected_overlay_and_cooldown(self):
        self.play(simulation={'events': [event('start', *(candidate(f'a{i}', i * 1440) for i in range(1, 7)))]})
        gen = Generator(invalid=True)
        result = self.run_to(8 * 1440, gen)
        self.assertEqual(result['director']['beats_attempted'], 3)
        self.assertEqual(len(gen.calls), 3)
        self.assertIsNone(self.store().get('causal/events/beat_a1'))
        self.assertEqual(self.store().get('director/a1')['cooldown_until'], 9 * 1440)

    def test_daily_budget_and_successful_wake_consumed(self):
        self.play(simulation={'events': [event('start', candidate('lo', 2, 0.1), candidate('hi', 2, 1.0))],
                              'director_config': {'max_beats_per_day': 1}})
        gen = Generator()
        self.assertEqual(self.run_to(2, gen)['director']['accepted'], ['hi'])
        self.assertEqual(self.run_to(3, gen)['director']['beats_attempted'], 0)
        self.assertEqual(self.run_to(1441, gen)['director']['beats_attempted'], 0)
        self.assertEqual(self.run_to(1442, gen)['director']['accepted'], ['lo'])
        self.assertTrue(self.store().get('director/hi')['resolved'])

    def test_watch_dirty_node_and_no_repeated_activation(self):
        risk = {'type': 'std.Percentage', 'label': '风险', 'audience': 'hidden', 'importance': 'normal'}
        self.play(graph={'node_types': {'graph.Shop': {'fields': {'risk': risk}}},
                         'nodes': {'shop': {'type': 'graph.Shop', 'properties': {'risk': 0}}}})
        self.play(simulation={'events': [event('watch', candidate('shop', 200, watch_field='risk',
                                                subgraph_root_id='node:shop'))]})
        self.play(2, graph={'nodes': {'shop': {'type': 'graph.Shop', 'properties': {'risk': 95}}}})
        gen = Generator()
        self.run_to(3, gen)
        self.run_to(201, gen)
        self.assertEqual(len(gen.calls), 1)
        self.assertEqual(gen.calls[0]['candidate']['total_score'], 0.95)

    def test_confirmation_blocks_retroactive_delisting(self):
        self.play(1, simulation={'events': [event('launch', event_type='menu_update', location_id='scene:cafe',
                                                facts={'menu': {'拿铁': 320}})]})
        with self.assertRaises(ValueError):
            self.play(9, simulation={'events': [event('past', fact('menu', '拿铁', op='not_contains',
                granularity='interval', valid_to=10), valid_time=0)]})
        self.assertIsNone(self.store().get('causal/events/past'))

    def test_declared_beat_and_rollback_on_invalid_schedule(self):
        with self.assertRaises(ValueError):
            self.play(simulation={'events': [event('bad')], 'schedule': [task('a', 1, followups=[task('b', 1)])]})
        self.assertIsNone(self.store().get('causal/events/bad'))
        beat = {'events': [event('knock')]}
        self.play(simulation={'events': [event('cue', candidate('npc', 10, beat=beat))]})
        self.play(11)
        self.assertEqual(self.store().get('causal/events/knock')['valid_time'], 10)

    def test_peak_retained_three_years(self):
        self.play(simulation={'director_config': {'max_beats_per_commit': 1},
            'events': [event('start', candidate('early', 2, 0.2), candidate('late', 800000, 0.95))],
            'schedule': [task('resolved', 900000, candidate('late', 900000, 0, resolved=True))]})
        gen = Generator()
        self.run_to(1576800, gen)
        self.assertEqual(len(gen.calls), 1)
        self.assertEqual(gen.calls[0]['window']['peak_at'], 800000)
        self.assertEqual(gen.calls[0]['window']['resolved_at'], 900000)
        self.assertEqual(gen.calls[0]['window']['final_score'], 0)

    def test_interrupt_does_not_commit_future_draft_or_pending(self):
        self.play(simulation={'events': [event('start', candidate('late', 101), candidate('early', 99),
                                               candidate('at_break', 100))],
            'schedule': [task('call', 100, requires_player_decision=True, reason='来电'),
                         task('same_tick', 100), task('after', 101)]},
            schedule=[{'kind': 'lighting', 'scene': 'cafe', 'after': 101, 'value': '暗'}])
        gen = Generator()
        result = self.run_to(20000, gen, turn=turn(20000, changes={'memory': {'next': '未来'}},
            simulation={'events': [event('future')]}))
        self.assertEqual(result['status'], 'interrupted')
        self.assertEqual(result['executed'], ['call', 'same_tick'])
        self.assertEqual(result['actual_end_time'], 100)
        self.assertEqual([call['candidate']['candidate_id'] for call in gen.calls], ['early'])
        state = tree.load(self.db, result['node'])
        self.assertEqual(state['world']['elapsed_minutes'], 100)
        self.assertEqual(state['turn']['narration'], '来电')
        self.assertNotEqual(state['memory']['next'], '未来')
        self.assertEqual(state['pending'][0]['due'], 101)
        self.assertIsNone(self.store().get('causal/events/future'))
        self.assertEqual(self.run_to(101)['executed'], ['after'])

    def test_candidate_interrupt_and_dynamic_followup(self):
        self.play(simulation={'schedule': [task('a', 1, followups=[task('b', 4, candidate(
            'decision', 7, requires_player_decision=True, reason='敲门'))]), task('c', 8)]})
        result = self.run_to(20000)
        self.assertEqual(result['actual_end_time'], 7)
        self.assertEqual(result['executed'], ['a', 'b'])
        self.assertEqual(self.run_to(20000)['executed'], ['c'])

    def test_dry_run_ten_times(self):
        first = self.play(simulation={'events': [event('start', candidate('npc', 1))]})
        gen = Generator()
        before = self.db.total_changes
        root = self.store().root_hash
        results = [self.run_to(5, gen, dry_run=True) for _ in range(10)]
        self.assertEqual(results, [results[0]] * 10)
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(tree.active(self.db)[1], first)
        self.assertEqual(self.store().root_hash, root)
        self.assertFalse(gen.calls)
        self.assertEqual(self.store().get('director/npc')['cooldown_until'], 0)

    def test_revision_conflict_aba(self):
        first = self.play(simulation={'events': [event('start', candidate('npc', 1))]})
        def concurrent(payload):
            with self.db:
                tree.move(self.db, 0)
                tree.move(self.db, first)
            return {'events': [event('wrong')]}
        with self.assertRaisesRegex(ValueError, '分支'):
            self.run_to(10, concurrent)
        self.assertIsNone(self.store().get('causal/events/wrong'))
        self.assertEqual(self.db.execute('SELECT count(*) FROM nodes').fetchone()[0], 2)

    def test_gc_keeps_cause(self):
        self.play(changes={'items': {'tea': {'name': '茶', 'lifecycle': {'policy': 'temporary', 'turns': 1}}}},
                  simulation={'events': [event('cup', facts={'item': 'tea', 'name': '茶'})]})
        last = self.play()
        self.assertNotIn('tea', tree.load(self.db, last)['items'])
        self.assertEqual(self.store().get('causal/events/cup')['facts']['name'], '茶')

    def test_field_history_and_branch(self):
        base = self.play(simulation={'field_types': {'stress': {'type': 'Decimal', 'merge': 'accumulate',
            'affected_tags': ['coffee']}}, 'profiles': {'scene:cafe': {'tags': ['coffee']}}})
        self.play(simulation={'fields': [{'key': 'stress', 'field_id': 'shortage', 'scope_node_id': 'world',
                                        'value': 0.4, 'valid_from': 1, 'valid_to': 50}]})
        self.assertEqual(entity_context(self.store(), 'scene:cafe', 20)['fields'], {'stress': 0.4})
        self.assertFalse(entity_context(self.store(), 'scene:street', 20)['fields'])
        self.assertFalse(entity_context(self.store(), 'scene:cafe', 50)['fields'])
        tree.mark(self.db, 'other', base, branch=True)
        self.assertFalse(entity_context(self.store(), 'scene:cafe', 20)['fields'])
