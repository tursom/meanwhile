"""The in-memory world transaction shared by preview and publication."""

from copy import deepcopy
import sqlite3
import unittest
from unittest.mock import patch

from domains import lifecycle, rules
from runtime import turn as runtime
import scenes
import state
import stdlib
import story
import timeline
import timers
from worldgraph import WorldGraph


def draft(minutes=0, **edits):
    return dict(input='观察', narration='时间流逝。', minutes=minutes, **edits)


class WorldTurnTest(unittest.TestCase):
    def test_preview_and_publication_each_run_one_plan_even_with_gc(self):
        root = state.initial(story_id='harbor', seed=1)
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, root)
        node = timeline.play(db, draft(
            schedule=[dict(after=30, kind='lighting', scene='studio', value='明亮')],
            changes={'items': {'slip': {'name': '便签', 'lifecycle': {'policy': 'temporary', 'turns': 1}}}}))
        before = timeline.load(db, node)
        changes = db.total_changes
        request = draft(60, invoke=[dict(actor='reporter', action='investigation.Spot')])
        with (patch.object(runtime, 'execute', wraps=runtime.execute) as execute,
              patch.object(rules, 'settle', wraps=rules.settle) as settle,
              patch.object(timers, 'settle', wraps=timers.settle) as due,
              patch.object(stdlib, 'settle_time', wraps=stdlib.settle_time) as clock,
              patch.object(lifecycle, 'collect', wraps=lifecycle.collect) as sweep):
            preview, report = story.preview_turn(before, request, db=db, node=node, agent_version='test')
            self.assertEqual(changes, db.total_changes)
            self.assertIn('item:slip', report['gc']['removed'])
            actual = timeline.load(db, timeline.play(db, request))
            for operation in (execute, settle, due, sweep):
                self.assertEqual(operation.call_count, 2)
            self.assertEqual([c.args[1] for c in clock.call_args_list if c.args[1]], [60, 60])
        self.assertEqual(preview, actual)
        self.assertEqual(before, timeline.load(db, node))
        self.assertEqual(actual['resources']['serial'], before['resources']['serial'] + 1)
        self.assertEqual(actual['scenes']['studio']['environment']['lighting'], '明亮')
        self.assertNotIn('slip', actual['items'])
        self.assertFalse(actual['pending'])

    def test_late_rejection_discards_draws_due_tasks_and_changes(self):
        root = state.initial(story_id='harbor', seed=1)
        before = state.advance(root, draft(schedule=[dict(after=1, kind='lighting', scene='studio', value='暗')]))
        original = deepcopy(before)
        graph = WorldGraph._from_validated(before)
        request = draft(5, invoke=[dict(actor='reporter', action='investigation.Spot')],
                        touch=['item:missing'])
        with self.assertRaisesRegex(ValueError, '未知互动对象'):
            graph.commit(request)
        self.assertEqual(before, original)
        self.assertFalse(graph.dirty)
        request.pop('touch')
        after = graph.commit(request)
        self.assertEqual(after.snapshot, state.advance(original, request))
        self.assertIn(('pending',), after.dirty)
        self.assertEqual(after._facts['resources']['serial'], 1)

    def test_handoff_route_and_manual_edits_share_one_placement_boundary(self):
        before = state.initial('春节')
        item = 'polar_bear_doll'
        give = dict(id='give', type='inventory.Give', roles={
            'actor': 'character:anna', 'recipient': 'character:tursom', 'item': 'item:' + item}, params={})
        request = draft(1, actions=[give], routes={'tursom': ['living_room', 'kitchen']},
                        changes={'characters': {'tursom': {'pose': '站在灶台旁。'}}})
        original = deepcopy(request)
        with patch.object(stdlib, 'settle_time', wraps=stdlib.settle_time) as clock:
            after = state.advance(before, request)
            clock.assert_called_once()
        self.assertEqual(request, original)
        self.assertEqual(scenes.item_rooms(after)[item], 'kitchen')
        self.assertEqual(scenes.owners(before)[item], 'anna')
        self.assertEqual(after['turn']['outcomes'][0]['id'], 'give')
        with self.assertRaises(ValueError):
            state.advance(before, {**request, 'changes': {'items': {item: {'name': '换掉身份'}}}})

    def test_independent_pulse_never_runs_native_operators(self):
        root = state.initial(story_id='chime', seed=1)
        before = state.advance(root, draft(schedule=[dict(after=1, kind='lighting', scene='room', value='暗')]))
        sleep = dict(id='sleep', type='chime.Sleep', roles={'actor': 'node:body'}, params={})
        with patch.object(timers, 'settle', side_effect=AssertionError('native queue')):
            switched = state.advance(before, dict(input='睡', narration='入梦。', advance={'event_only': True},
                                                  actions=[sleep]))
            result = WorldGraph._from_validated(switched).commit(
                dict(input='等', narration='静候。', advance={'clock': 'chime.Dream', 'ticks': 2}))
        for key in ('world', 'pending', 'tracking'):
            self.assertEqual(result._facts[key], before[key])
        self.assertEqual(result._facts['step'], before['step'] + 2)
        self.assertEqual(result.gc_report, {})
        self.assertEqual(result.rule_effects, [])

    def test_host_only_options_cannot_be_requested_by_draft(self):
        graph = WorldGraph._from_validated(state.initial('春节'))
        for extra in ({'simulation': {}}, {'local': True}, {'count_turn': False}, {'plan': []}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                graph.commit(draft(**extra))
        preview = graph.commit(draft(1), count_turn=False)
        self.assertEqual(preview._facts['tracking']['turn'], graph._facts['tracking']['turn'])
        self.assertEqual(preview._facts['world']['elapsed_minutes'], 1)
