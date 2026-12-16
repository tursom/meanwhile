"""Run with the PyO3 module installed and engine/ on PYTHONPATH."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from native_story import Story, ConflictError
from meanwhile_native import Plan, query


class HostTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / '白夜.mw'

    def test_history_and_receipts(self):
        draft = dict(input='稍等', narration='街上开始下雪。', minutes=1,
                     changes={'characters': {'anna': {'pose': '坐下'}}})
        with closing(Story(self.path, create=True)) as world:
            info = world.start(seed=1)
            base = info['branches']['main']
            args = dict(branch='main', expected=base, request_id='first')
            self.assertIn(draft['narration'], world.play(draft, preview=True, **args)['result']['rendered'])
            self.assertEqual(info, world.info())
            result = world.play(draft, **args)
        with closing(Story(self.path)) as world:
            self.assertEqual(world.read(1, 'characters', 'anna', 'pose'), '坐下')
            self.assertNotEqual(world.read(0, 'characters', 'anna', 'pose'), '坐下')
            pos = world.fork('side', 1)['branches']['main']
            world.undo('main', pos)
            self.assertEqual(world.play(draft, **args), dict(replayed=True, result=result['result']))
            with self.assertRaises(ConflictError):
                world.play(dict(draft, minutes=2), **args)
            with self.assertRaises(ConflictError):
                world.play(draft, branch='main', expected=base, request_id='stale')
            pos = world.info()['branches']['side']
            world.play(draft, branch='side', expected=pos, request_id='second')
            self.assertEqual(world.info()['branches']['main']['head'], 0)
            self.assertEqual(world.info()['branches']['side']['head'], 2)

    def test_personal_memories_survive_reopen(self):
        with closing(Story(self.path, create=True)) as world:
            pos = world.start(seed=10)['branches']['main']
            event = dict(summary='meeting', participants=['anna'], witnesses=['tursom'],
                         perspectives={'anna': 'private'})
            draft = dict(input='观察', narration='相遇。', minutes=1, graph={'events': {'meeting': event}})
            world.play(draft, branch='main', expected=pos, request_id='event')
        with closing(Story(self.path)) as world:
            self.assertEqual(world.memories(1, 'anna')[-1]['summary'], 'private')
            self.assertEqual(world.memories(1, 'tursom')[-1]['summary'], 'meeting')

    def test_speech_follows_action_order_and_is_not_redelivered(self):
        actions = [dict(id=key, type='speech.Say', roles=dict(actor='character:anna', room='scene:street'),
                        params=dict(words=line)) for key, line in [('z', '早。'), ('a', '走吧。')]]
        draft = dict(input='听', minutes=1, actions=actions, narration=[
            dict(type='narrative.Utterance', action=action['id']) for action in actions])
        with closing(Story(self.path, create=True)) as world:
            pos = world.start(story_id='old-town', seed=19)['branches']['main']
            args = dict(branch='main', expected=pos, request_id='heard')
            preview = world.play(draft, preview=True, **args)
            self.assertEqual(world.memories(0, 'tursom'), [])
            receipt = world.play(draft, **args)
            self.assertEqual(preview['result']['rendered'], receipt['result']['rendered'])
        with closing(Story(self.path)) as world:
            self.assertTrue(world.play(draft, **args)['replayed'])
            self.assertEqual([m['summary'] for m in world.memories(1, 'tursom')],
                             ['听到有人说：“早。”', '听到有人说：“走吧。”'])
            self.assertEqual([m['role'] for m in world.memories(1, 'anna')], ['core.Participated'] * 2)

    def test_source_protection_reopen_and_branch(self):
        actions = [dict(id=key, type='speech.Say', roles=dict(actor='character:anna', room='scene:street'),
                        params=dict(words='你好。')) for key in ('z', 'a')]
        base = dict(input='观察', narration='街边。', minutes=1)
        event = dict(summary='第二次问好')
        draft = dict(base, actions=actions, graph=dict(events={'hello': event}, event_sources={'hello': 'a'}))
        late = dict(base, graph=dict(events={'hello': dict(event, participants=['anna'])}))
        with closing(Story(self.path, create=True)) as world:
            info = world.start(seed=1)
            args = dict(branch='main', expected=info['branches']['main'], request_id='greet')
            world.play(draft, preview=True, **args)
            self.assertEqual(world.info(), info)
            world.play(draft, **args)
        with closing(Story(self.path)) as world:
            def private(node):
                return world._call('read', node=node, section='private')
            self.assertTrue(world.play(draft, **args)['replayed'])
            self.assertEqual(private(0)['@scope/manifest'], 'meanwhile.scopes/1')
            rows = private(1)
            self.assertEqual(rows['@scope/manifest'], 'meanwhile.scopes/3')
            key = f"@scope/event_sources/{rows['events/hello'][0]:020}"
            self.assertEqual(rows[key], dict(save_id=info['save_id'], node=1, ordinal=1))
            branches = world.fork('side', 1)['branches']
            for name, expected in branches.items():
                with self.assertRaisesRegex(ValueError, '不能追加受众'):
                    world.play(late, branch=name, expected=expected, request_id='late' + name)
            world.play(dict(base, graph=dict(events={'hello': None})), branch='side',
                       expected=branches['side'], request_id='remove')
            self.assertNotIn(key, private(2))
            self.assertEqual(private(1), rows)
            self.assertEqual(world.memories(2, 'anna'), world.memories(1, 'anna'))
            for field in (key, 'events/hello', '$serial'):
                candidate, frame = world._begin('play', base, branch='main', expected=branches['main'],
                                                request_id='forge')
                after = frame['state']
                after['step'] += 1
                del frame['private'][field]
                with self.assertRaisesRegex(ValueError, 'engine-owned'):
                    world._finish(candidate, after, frame['private'], {}, False,
                                  journal=dict(channel=[1, 1], events=['hello'], observations=[]))
            self.assertEqual(world.info()['branches']['main'], branches['main'])

    def test_clock_and_validation(self):
        with closing(Story()) as world:
            info = world.start(story_id='chime', seed=5)
            args = dict(branch='main', expected=info['branches']['main'], request_id='clock')
            draft = dict(input='等一会', narration='钟响了。', minutes=3)
            for bad in [dict(draft, simulation={'unknown': True}), dict(draft, minutes=-1)]:
                with self.assertRaises(ValueError):
                    world.play(bad, **args)
            self.assertEqual(world.info(), info)
            world.play(draft, **args)
            self.assertEqual(world.read(1, 'world', 'elapsed_minutes'), 3)

    def test_raw_writes_and_inconsistent_candidates_cannot_publish(self):
        with closing(Story()) as world:
            info = world.start(seed=3)
            args = dict(branch='main', expected=info['branches']['main'], request_id='guard')
            for op in ('preview', 'commit'):
                with self.assertRaisesRegex(ValueError, 'validated candidate'):
                    world._call(op, turn=dict(**args, edits=[], result={}))
            for kind, error in [('play', 'clock mismatch'), ('author.preview', 'unknown story operation')]:
                candidate, frame = world._begin(kind, {'minutes': 1}, **args)
                after = frame['state']
                after['step'] += 1
                minutes = 2 if kind == 'play' else 0
                after['turn'] = dict(minutes=minutes)
                after['world']['elapsed_minutes'] += minutes
                after['tracking']['turn'] += int(kind == 'play')
                journal = dict(channel=[1, 1], events=[], speech=[]) if kind == 'play' else None
                with self.assertRaisesRegex(ValueError, error):
                    world._finish(candidate, after, frame['private'], {}, False, journal=journal)
                with self.assertRaisesRegex(RuntimeError, 'consumed'):
                    candidate.inputs()
            self.assertEqual(world.info(), info)
            self.assertIsNone(world._call('find_receipt', request_id='guard'))

    def test_bindings(self):
        plan = Plan('{"op":"mul","args":[{"field":"x"},3]}')
        self.assertEqual(plan.run('{"x":4}'), '12')
        self.assertEqual(plan.run('{"x":5}'), '15')
        graph = dict(nodes=[dict(id='A', gen=1, type='room', attrs={})], edges=[])
        request = dict(op='aggregate', graph=graph, node=dict(id='A', gen=1), spec={'reducer': 'count'})
        self.assertEqual(json.loads(query(json.dumps(request)))['value'], 0)


if __name__ == '__main__':
    unittest.main()
