"""Local host integration on synthetic, in-memory native worlds only."""
from contextlib import closing
import json
import unittest

from native_story import ConflictError, Story


def request(story, key, branch='main'):
    return dict(branch=branch, expected=story.info()['branches'][branch], request_id=key)


def private(story, node):
    return story._call('read', node=node, section='private')


class ManagementTests(unittest.TestCase):
    def new(self, story_id='old-town'):
        world = self.enterContext(closing(Story()))
        world.start(story_id=story_id, seed=12)
        return world

    def test_review_is_read_only_and_bound_to_the_exact_target_and_draft(self):
        world = self.new()
        world.fork('side', 0)
        original = world.info()
        draft = dict(intent='test status', operations=[dict(op='status', target='item:suitcase',
                     id='test', label='test', minutes=30, policy='author_only')])
        review = world.author_preview(draft, **request(world, 'review'))['result']
        self.assertEqual(original, world.info())
        self.assertIsNone(world._call('find_receipt', request_id='review'))
        self.assertFalse(review['applied'])
        self.assertEqual(review['version'], world.version('main'))
        self.assertRegex(review['approval'], '^[0-9a-f]{64}$')
        self.assertTrue(any(c['path'][0] == 'author' for c in review['changes']))
        confirm = dict(version=review['version'], approval=review['approval'])
        other = self.new()
        for target, branch, change, auth in [
            (world, 'main', draft, dict(confirm, approval=None)),
            (world, 'main', draft, dict(confirm, version='wrong')),
            (world, 'main', dict(draft, intent='different'), confirm),
            (world, 'side', draft, dict(confirm, version=world.version('side'))),
            (other, 'main', draft, dict(confirm, version=other.version('main'))),
        ]:
            with self.assertRaises(ConflictError):
                target.author_apply(change, **auth, **request(target, 'invalid', branch))
        self.assertEqual(original, world.info())
        self.assertEqual(other.info()['next'], 1)
        args = request(world, 'apply')
        result = world.author_apply(draft, **confirm, **args)
        self.assertTrue(result['result']['applied'])
        self.assertEqual(world.author_apply(draft, **confirm, **args)['result'], result['result'])
        self.assertEqual(world.read(1, 'step'), 1)
        self.assertEqual(world.read(1, 'tracking', 'turn'), world.read(0, 'tracking', 'turn'))
        self.assertEqual(world.read(1, 'world'), world.read(0, 'world'))
        self.assertEqual(private(world, 0), private(world, 1))
        self.assertEqual(world.author_history(branch='main'), [dict(node=1, step=1, **draft)])
        self.assertEqual(world.author_history(branch='side'), [])
        with self.assertRaises(ValueError):
            world.play(dict(input='test', narration='test', minutes=0, status_values={'test': False}),
                       **request(world, 'ordinary'))
        world.undo('main', world.info()['branches']['main'])
        self.assertEqual(world.author_history(branch='main'), [])
        with self.assertRaises(ConflictError):
            world.author_apply(draft, **confirm, **request(world, 'after-undo'))

    def test_travel_carries_only_requested_subjective_memories_and_items(self):
        source = self.new()
        target = self.new('herbalist')
        event = dict(summary='secret-objective', participants=['anna'], witnesses=['tursom'],
                     perspectives=dict(anna='personal-account', tursom='secret-other'))
        source.play(dict(input='secret-input', narration='secret-output', minutes=2,
                         changes=dict(memory=dict(recent='secret-recent', long_term='secret-long')),
                         graph=dict(events=dict(meeting=event))), **request(source, 'event'))
        source.play(dict(input='later', narration='later', minutes=1,
                         graph=dict(events=dict(later=dict(summary='secret-later', participants=['anna'])))),
                    **request(source, 'later'))
        info = source.info()
        args = dict(alias='guest', source_node=1, mode='travel', memories=True,
                    relationship=True, items=['polar_bear_doll'], **request(target, 'travel'))
        result = target.visit(source, 'anna', **args)
        self.assertNotIn('personal-account', json.dumps(result))
        state = target.read(1)
        self.assertNotIn('secret-', json.dumps([state, private(target, 1), result]))
        self.assertIn('personal-account', state['visitors']['guest']['memories'])
        self.assertEqual(state['characters']['guest']['inventory'], ['guest__polar_bear_doll'])
        self.assertEqual(state['characters']['guest']['cash'], 0)
        self.assertIn('guest->traveler', state['relationships'])
        self.assertEqual(state['resources']['catalog'], target.read(0, 'resources', 'catalog'))
        self.assertTrue(target.visit(source, 'anna', **args)['replayed'])
        target.depart('guest', **request(target, 'leave'))
        self.assertNotIn('guest__polar_bear_doll', target.read(2, 'items'))
        self.assertNotIn('guest->traveler', target.read(2, 'relationships'))
        self.assertEqual(source.info(), info)

    def test_guest_control_and_cancelled_pose(self):
        source = self.new()
        target = self.new('herbalist')
        info = target.info()
        args = dict(alias='guest', source_node=0, **request(target, 'guest'))
        for src, who, options in [(target, 'keeper', {}), (source, 'tursom', {}),
                                  (source, 'anna', dict(memories=True)),
                                  (source, 'anna', dict(memories='false', mode='travel'))]:
            with self.assertRaises(ValueError):
                target.visit(src, who, **args, **options)
        target.visit(source, 'anna', preview=True, **args)
        self.assertEqual(target.info(), info)
        target.visit(source, 'anna', **args)
        self.assertEqual(target.read(1, 'visitors', 'guest', 'memories'), [])
        self.assertEqual(target.read(1, 'characters', 'guest', 'inventory'), [])
        self.assertFalse(target.read(1, 'characters', 'guest', 'profile').get('by_origin'))
        tasks = [dict(scene='porch', kind='pose', target=who, after=5, value='wait')
                 for who in ['guest', 'keeper']]
        target.play(dict(input='test', narration='test', minutes=1, schedule=tasks), **request(target, 'plan'))
        target.control('guest', **request(target, 'control'))
        self.assertEqual(target.read(3, 'controlled_id'), 'guest')
        self.assertEqual(target.read(3, 'world'), target.read(2, 'world'))
        pending = target.read(3, 'pending')
        self.assertEqual([v['task']['target'] for v in pending], ['keeper'])
        self.assertEqual([v for k, v in private(target, 3).items() if k.startswith('@due/')], pending)
        with self.assertRaises(ValueError):
            target.depart('guest', **request(target, 'denied'))
        target.control('traveler', **request(target, 'back'))
        target.depart('guest', **request(target, 'leave'))
        self.assertNotIn('guest', target.read(5, 'characters'))
        self.assertNotIn('guest', target.read(5, 'resources', 'visitor_cast'))

    def test_formal_program_cannot_be_bypassed_on_either_side(self):
        local = self.new()
        bound = self.enterContext(closing(Story()))
        records = private(local, 0)
        records['scope/program/meta'] = dict(bindings=dict(native_turn_v1='formal'))
        info = bound._call('start', save_id='bound', state=local.read(0), private=records)
        draft = dict(intent='test', operations=[dict(op='mode', enabled=True)])
        with self.assertRaises(ValueError):
            bound.author_preview(draft, **request(bound, 'review'))
        with self.assertRaises(ValueError):
            bound.control('anna', **request(bound, 'control'))
        for src, dst in [(local, bound), (bound, local)]:
            with self.assertRaises(ValueError):
                dst.visit(src, 'anna', alias='guest', source_node=0, **request(dst, 'guest'))
        self.assertEqual(bound.info(), info)
        self.assertEqual(local.info()['next'], 1)


if __name__ == '__main__':
    unittest.main()
