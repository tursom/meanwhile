"""Cross-entry scheduling, write barriers and branch-local delayed rewrites."""

from copy import deepcopy
import unittest

from contracts import for_registry
from state import advance, initial, normalize
from test_blocks import turn
from test_simulation import task as interrupt
from test_timers import graph, task
from native_db import temporary
import timeline as tree
import timers


def light(after=5, value='亮'):
    return dict(kind='lighting', scene='bedroom', after=after, value=value)


class SceneScheduling(unittest.TestCase):
    def test_player_pose_forbidden_on_load(self):
        root = initial('春节')
        root['pending'] = [{'due': 5, 'task': dict(light(), kind='pose', target=root['controlled_id'])}]
        with self.assertRaisesRegex(ValueError, '玩家'):
            normalize(root)

    def test_same_field_and_implicit_writes(self):
        plan = [light(), dict(light(), kind='facility', target='bed', value='铺好'),
                dict(light(), kind='pose', target='anna', value='起身'),
                dict(light(), kind='temperature', target='tea', value='25')]
        saved = advance(initial('春节'), turn(0, schedule=plan, changes={'items': {'tea': {'name': '茶'}}}))
        for patch in [{'environment': {'lighting': '亮'}}, {'environment': None},
                      {'facilities': {'bed': '收好'}}, {'facilities': None}]:
            with self.subTest(patch=patch), self.assertRaisesRegex(ValueError, '冲突'):
                advance(saved, turn(10, changes={'scenes': {'bedroom': patch}}))
        for edits in [{'changes': {'characters': {'anna': {'pose': '睡觉'}}}},
                      {'changes': {'items': {'tea': {'temperature': 70}}}},
                      {'routes': {'anna': ['living_room']}}]:
            with self.subTest(edits=edits), self.assertRaisesRegex(ValueError, '冲突'):
                advance(saved, turn(5, **edits))
        self.assertEqual(len(saved['pending']), 4)
        result = advance(saved, turn(5, changes={'scenes': {'bedroom': {
            'environment': {'humidity': 77}, 'facilities': {'window': '透风'}}}}))
        self.assertFalse(result['pending'])
        room = result['scenes']['bedroom']
        self.assertEqual(room['environment']['lighting'], '亮')
        self.assertEqual(room['environment']['humidity'], 77)
        self.assertEqual(room['facilities']['bed'], '铺好')
        self.assertEqual(room['facilities']['window'], '透风')
        self.assertEqual(result['characters']['anna']['pose'], '起身')
        self.assertEqual(result['items']['tea']['temperature'], 25)

    def test_duplicate_minute_and_order(self):
        root = initial('春节')
        with self.assertRaisesRegex(ValueError, '冲突'):
            advance(root, turn(0, schedule=[light(), light(value='暗')]))
        saved = advance(root, turn(0, schedule=[light(6, '暗'), light()]))
        with self.assertRaisesRegex(ValueError, '冲突'):
            advance(saved, turn(2, schedule=[light(3)]))
        self.assertEqual(advance(saved, turn(7))['scenes']['bedroom']['environment']['lighting'], '暗')


def delayed(after=5, **overrides):
    action = dict(id='dim', type='demo.Dim', roles={'gem': 'node:gem'}, params={})
    return {'after': after, 'action': {**action, **overrides}}


class ScheduledAction(unittest.TestCase):
    def setUp(self):
        self.data = initial('春节')
        self.data['graph'].update({k: v for k, v in graph().items() if k in ('nodes', 'node_types')})
        dim = {'roles': {'gem': 'graph.Crystal'}, 'record': {'type': 'demo.Dimmed'},
               'effects': [{'write': {'owner': 'gem', 'field': 'energy', 'op': 'decrease', 'value': 1}}]}
        self.data['rewrites'].update(transforms={'demo.Dim': dim}, scheduled=['demo.Dim'])
        self.data = normalize(self.data)
        self.parse = for_registry(self.data['definitions']).turn.model_validate

    def register(self, **edits):
        data = deepcopy(self.data)
        timers.finish(self.data, data, self.parse(turn(0, timers=edits)).timers)
        timers.validate(data)
        return data

    def test_dispatch_order_writes_and_consumption(self):
        import scenes
        data = self.register(z=delayed(), a=delayed(), b=task(), later=delayed(7), first=delayed(1))
        scenes.schedule(data, [light(5), light(2, '暗'), light(6, '微亮')])
        calls = []
        room = data['scenes']['bedroom']
        old = room['environment']['lighting']

        def run(action, due, key):
            self.assertEqual(action, delayed()['action'])
            calls.append((due, key, room['environment']['lighting'],
                          data['graph']['nodes']['gem']['properties']['energy']))

        data['world']['elapsed_minutes'] = 6
        writes = timers.settle(data, self.parse(turn(6)), set(), [], run_action=run)
        self.assertEqual(writes, {('scene:bedroom', 'environment.lighting'), ('node:gem', 'energy')})
        self.assertEqual(calls, [(1, 'first', old, 15), (5, 'a', '亮', 15), (5, 'z', '亮', 17)])
        self.assertEqual(room['environment']['lighting'], '微亮')
        self.assertEqual(set(data['timers']), {'later'})
        self.assertFalse(data['pending'])
        data['world']['elapsed_minutes'] = 7
        timers.settle(data, self.parse(turn(1, timers={'later': None})), set(), [], run_action=self.fail)
        self.assertFalse(data['timers'])

    def test_permissions_on_registration_load_and_dispatch(self):
        valid = self.register(tick=delayed())
        for bad in [delayed(type='economy.Pay'), delayed(type='demo.Unknown'),
                    delayed(roles={'actor': 'character:anna'}), delayed(roles={'actor': 'node:gem'}),
                    delayed(roles={'gem': 'character:tursom'}), delayed(roles={'gem': 'character:anna'}),
                    delayed(roles={'gem': 'node:missing'}), {**delayed(), **task()}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.register(tick=bad)
        for change in [{'scheduled': []}, {'transforms': {}},
                       {'transforms': {'demo.Dim': {'roles': {'actor': 'core.Character'}}}}]:
            data = deepcopy(valid)
            data['rewrites'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                timers.validate(data)
            data['world']['elapsed_minutes'] = 5
            with self.assertRaises(ValueError):
                timers.settle(data, self.parse(turn(5)), set(), [], run_action=self.fail)

    def test_role_orphan_or_retyping_cancels(self):
        saved = self.register(tick=delayed())
        for nodes in [{}, {'gem': {'type': 'graph.Other'}}]:
            changed = deepcopy(saved)
            changed['graph']['nodes'] = nodes
            timers.prune(changed, saved)
            self.assertFalse(changed['timers'])
        self.assertIn('tick', saved['timers'])

    def test_forged_native_declarations_cannot_reach_callback(self):
        for name in ['economy.Pay', 'spatial.Move', 'composition.Delete']:
            data = self.register(tick=delayed())
            data['rewrites']['transforms'][name] = data['rewrites']['transforms']['demo.Dim']
            data['rewrites']['scheduled'].append(name)
            data['timers']['tick']['action']['type'] = name
            data['world']['elapsed_minutes'] = 5
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, '调度许可'):
                timers.settle(data, self.parse(turn(5)), set(), [], run_action=self.fail)

    def test_typed_reference_parameters(self):
        dim = self.data['rewrites']['transforms']['demo.Dim']
        dim['params'] = {'subject': 'core.CharacterRef'}
        with self.assertRaisesRegex(ValueError, '人物引用'):
            self.register(tick=delayed(params={'subject': 'anna'}))
        dim['params'] = {'subject': 'core.ItemRef'}
        self.data = advance(self.data, turn(0, changes={'items': {'ticket': {'name': '票'}}}))
        data = self.register(tick=delayed(params={'subject': 'ticket'}))
        del data['items']['ticket']
        timers.prune(data)
        self.assertFalse(data['timers'])

    def test_conflict_rollback_and_gc(self):
        saved = advance(self.data, turn(0, timers={'tick': delayed()}))
        with self.assertRaisesRegex(ValueError, '冲突'):
            advance(saved, turn(5, graph={'property_edits': {'node:gem': {'energy': 12}}}))
        self.assertEqual(saved['graph']['nodes']['gem']['properties']['energy'], 15)
        self.assertIn('tick', saved['timers'])
        deleted = advance(saved, turn(0, graph={'nodes': {'gem': None}}))
        self.assertFalse(deleted['timers'])
        self.data['graph']['nodes']['gem']['lifecycle'] = {'policy': 'temporary', 'turns': 1}
        gc = advance(normalize(self.data), turn(1, timers={'tick': delayed()}))
        self.assertFalse(gc['timers'])

    def test_interrupt_replay_and_fork(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, self.data)
        first = tree.play(db, turn(0, timers={'tick': delayed(3), 'later': delayed(4)}, schedule=[light(3)],
                                   simulation={'schedule': [interrupt('call', 3, requires_player_decision=True,
                                                                     reason='来电')]}))
        interrupted = tree.play(db, turn(20, timers={'tick': None, 'lost': delayed(9)}))
        end = tree.load(db, interrupted)
        self.assertEqual(end['world']['elapsed_minutes'], 3)
        self.assertEqual(set(end['timers']), {'later'})
        self.assertEqual(end['scenes']['bedroom']['environment']['lighting'], '亮')
        self.assertEqual([(entry['id'], entry['type'], entry['at']) for entry in end['turn']['outcomes']],
                         [('@timer/tick', 'demo.Dimmed', 3)])
        self.assertEqual(end['graph']['nodes']['gem']['properties']['energy'], 14)
        preview = tree.reader(db, interrupted).preview(turn(10))
        self.assertEqual(preview['turn']['outcomes'][0]['at'], 4)
        self.assertEqual(tree.load(db, interrupted), end)
        fired = tree.play(db, turn(10))
        tree.mark(db, 'cancel', interrupted, branch=True)
        branch = tree.play(db, turn(10, timers={'later': None}))
        self.assertEqual(tree.load(db, branch)['graph']['nodes']['gem']['properties']['energy'], 14)
        self.assertEqual(tree.load(db, fired)['graph']['nodes']['gem']['properties']['energy'], 13)
        self.assertEqual(set(tree.load(db, first)['timers']), {'tick', 'later'})
