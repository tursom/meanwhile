"""Staged spatial writes, route witnesses and scene clocks on detached records."""

from copy import deepcopy
from types import SimpleNamespace
import unittest

import scenes


def snapshot():
    return dict(
        controlled_id='p', world=dict(elapsed_minutes=20, location='A'),
        scenes={k: dict(name=k.upper(), last_updated=1) for k in 'abcdef'},
        passages={k: dict(a=k[0], b=k[1], door='open') for k in ('ab', 'bc', 'cd')},
        generations={'passage:ab': 3, 'passage:bc': 8},
        characters={
            'p': dict(spatial=dict(scene='a', facing='north'), inventory=['bag'], pose='坐着',
                      pose_brief='坐', posture='坐', gaze_scene='b', gaze='q'),
            'q': dict(spatial=dict(scene='a'), inventory=[], pose='站着', gaze='p'),
        },
        items={'tea': dict(name='茶', location=dict(target='bag', relation='inside')),
               'bag': dict(name='包', location=None)},
        turn=dict(routes={}, schedule=[]), pending=[])


def task(kind, target=None, value='亮', after=5, scene='a'):
    return dict(kind=kind, target=target, value=value, after=after, scene=scene)


class NativeSpatial(unittest.TestCase):
    def test_arrival_replaces_shared_fields_and_records_every_hop(self):
        before = snapshot()
        staged = deepcopy(before)
        actor = staged['characters']['p']
        actor['spatial'] = before['characters']['p']['spatial']
        trace = SimpleNamespace(result={}, claims=set())
        edits = {'characters': {'p': {'spatial': {'facing': 'south'}, 'posture': '坐'}}}
        touched = scenes.apply_native(before, staged, {'p': ['b', 'c', 'b']}, edits, trace=trace)
        self.assertEqual(touched, {'a', 'b', 'c'})
        self.assertEqual(trace.result['route'], [('a', 'passage:ab', 3, 'b'), ('b', 'passage:bc', 8, 'c'),
                                                ('c', 'passage:bc', 8, 'b')])
        self.assertEqual(trace.claims, {('character:p', f) for f in ('spatial', 'pose', 'pose_brief', 'gaze_scene')})
        self.assertEqual(actor['spatial'], dict(scene='b', facing='south', covered_by=None, anchor=None))
        self.assertEqual((actor['pose'], actor['pose_brief'], actor['posture']), ('刚刚抵达。', None, '坐'))
        self.assertIsNone(actor['gaze'])
        self.assertIsNone(staged['characters']['q']['gaze'])
        self.assertEqual(staged['world']['location'], 'B')
        self.assertEqual(staged['scenes'], before['scenes'])
        self.assertEqual(before, snapshot())

    def test_move_and_handoff_share_arrival_positions(self):
        before = snapshot()
        staged = deepcopy(before)
        routes = {'p': ['b'], 'q': ['b']}
        changes = dict(characters={'p': dict(inventory=[]), 'q': dict(inventory=['bag'])})
        for who, edit in changes['characters'].items():
            staged['characters'][who].update(edit)
        scenes.move(before, staged, routes, changes)
        self.assertEqual(staged['characters']['p']['gaze'], 'q')
        scenes.relocate_items(before, staged, changes, routes)
        self.assertEqual(scenes.owners(staged), {'bag': 'q'})
        self.assertEqual(scenes.item_rooms(staged), {'bag': 'b', 'tea': 'b'})
        dropped = deepcopy(staged)
        dropped['characters']['q']['inventory'] = []
        scenes.relocate_items(staged, dropped, {})
        self.assertEqual(dropped['items']['bag']['location'], dict(scene='b', relation='at', anchor=None, target=None))
        self.assertEqual(scenes.item_rooms(dropped, {})['tea'], 'b')

    def test_round_trip_invalidates_nested_residue_even_without_room_change(self):
        before = snapshot()
        before['items']['tea']['lifecycle'] = dict(detail=dict(scene='a'))
        staged = deepcopy(before)
        scenes.apply_native(before, staged, {'p': ['b', 'a']}, {})
        self.assertIsNone(staged['items']['tea']['lifecycle'])
        self.assertEqual(scenes.item_rooms(staged), scenes.item_rooms(before))
        self.assertIsNotNone(before['items']['tea']['lifecycle'])

    def test_duplicate_hands_and_cycles_fail_before_transfer(self):
        state = snapshot()
        actor = state['characters']['p']
        actor['hands'] = dict(left='tea', right='tea')
        with self.assertRaisesRegex(ValueError, '同一物品不能重复占用两只手'):
            scenes.owners(state)
        actor.update(inventory=[], hands={})
        state['items']['bag']['location'] = dict(target='tea', relation='inside')
        with self.assertRaisesRegex(ValueError, '循环嵌套：tea'):
            scenes.item_rooms(state)

    def test_clock_union_and_pruning_preserve_old_queue_for_recorder(self):
        before = snapshot()
        staged = deepcopy(before)
        scenes.schedule(staged, [task('temperature', 'tea', '10'), task('lighting')])
        old = staged['pending']
        staged['turn'].update(routes={'p': ['b', 'c']}, schedule=[task('temperature', 'tea', '-7', scene='c')])
        scenes.finish(before, staged, dict(scenes={'e': {}}, passages={'cd': {}}))
        self.assertEqual([r['last_updated'] for r in staged['scenes'].values()], [20, 20, 20, 20, 20, 1])
        self.assertEqual([e['task']['scene'] for e in old], ['a', 'a'])
        self.assertEqual([e['task']['scene'] for e in staged['pending']], ['a', 'c'])
        self.assertIs(staged['pending'][0], old[1])

    def test_schedule_stable_ties_and_exact_deadlines(self):
        state = snapshot()
        now = state['world']['elapsed_minutes'] = 2 ** 80
        queue = state['pending']
        tasks = [task('lighting'), task('temperature', 'tea', '-0012'), task('pose', 'q', '站起', after=1)]
        scenes.schedule(state, tasks)
        self.assertIs(state['pending'], queue)
        self.assertEqual([e['due'] for e in queue], [now + 1, now + 5, now + 5])
        self.assertEqual([e['task'] for e in queue], [tasks[2], tasks[0], tasks[1]])
        with self.assertRaisesRegex(ValueError, f'场景定时任务冲突：{now + 5}'):
            scenes.schedule(state, [tasks[0]])

    def test_task_receipts_and_no_writes_to_departed_targets(self):
        state = snapshot()
        room = state['scenes']['a']
        env = room['environment'] = {'lighting': None, 'humidity': 15}
        handlers = scenes.SceneTasks(state, tracing=True)
        self.assertEqual(handlers.run(task('lighting'), apply=True), dict(before=None, after='亮'))
        self.assertEqual(env, {'lighting': None, 'humidity': 15})
        self.assertEqual(room['environment'], {'lighting': '亮', 'humidity': 15})
        temp = task('temperature', 'tea', '-0012')
        self.assertEqual(handlers.run(temp, apply=True), dict(after=-12))
        self.assertEqual(handlers.run(temp, apply=True), dict(before=-12, after=-12))
        for bad in ('+1', '１２', '-12345', '2\n'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, '温度须填整数文本'):
                handlers.run(dict(temp, value=bad), apply=True)
        state['characters']['q']['spatial']['scene'] = 'b'
        self.assertIsNone(handlers.run(task('pose', 'q', '走动'), apply=True))
        self.assertEqual(state['characters']['q']['pose'], '站着')
        with self.assertRaisesRegex(ValueError, '不得自动替玩家行动'):
            handlers.run(task('pose', 'p', '走动'), apply=True)
