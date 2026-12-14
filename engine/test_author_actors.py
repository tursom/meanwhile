"""Author actor operations are snapshot edits, not ordinary turns."""

from copy import deepcopy
import unittest

import author_actors
from author_contract import AuthorState
import authoring
import scenes
import state


def initial(story='old-town'):
    data = state.initial(story_id=story)
    data['author'] = AuthorState().model_dump()
    return data


class AuthorActorsTest(unittest.TestCase):
    def reject(self, data, op, message='.'):
        before = deepcopy(data)
        with self.subTest(op=op), self.assertRaisesRegex(ValueError, message):
            author_actors.apply(data, op)
        self.assertEqual(data, before)

    def test_one_management_step_then_ordinary_turn(self):
        previous = state.initial()
        draft = {'intent': '让旅箱通过一个直接授权站点感知现场', 'operations': [
            {'op': 'embody', 'target': 'item:suitcase', 'id': 'echo', 'name': '旅箱'},
            {'op': 'capability', 'target': 'character:echo', 'add': ['perception.Network'], 'sources': ['anna']},
            {'op': 'control', 'target': 'character:echo'},
        ]}
        result = authoring.apply(previous, draft)
        self.assertNotIn('echo', previous['characters'])
        self.assertEqual(result['step'], previous['step'] + 1)
        self.assertEqual(result['tracking']['turn'], previous['tracking']['turn'])
        self.assertEqual(result['world']['elapsed_minutes'], previous['world']['elapsed_minutes'])
        self.assertEqual(result['generations']['character:echo'], 1)
        turn = {'input': '观察', 'narration': '街道很安静。', 'minutes': 1}
        after = state.advance(result, turn)
        self.assertEqual(after['controlled_id'], 'echo')
        self.assertEqual(after['author']['avatars'], {'echo': 'item:suitcase'})
        self.assertEqual(set(scenes.view(after, 'echo')['sources']), {'anna'})
        for edit in ({'author': {}}, {'characters': {'echo': {'observation_sources': ['tursom']}}},
                     {'characters': {'echo': {'capabilities': ['economy.Wallet']}}}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                state.advance(result, {**turn, 'changes': edit})

    def test_embody_creates_only_an_independent_identity(self):
        data = initial()
        before = deepcopy(data)
        author_actors.apply(data, {'op': 'embody', 'id': 'case', 'target': 'item:suitcase', 'name': '旅箱'})
        self.assertEqual(data['characters']['case'], state.character({
            'schema_version': 1, 'id': 'case', 'identity': {'name': '旅箱'}}))
        self.assertEqual(data['author']['avatars'], {'case': 'item:suitcase'})
        self.assertEqual(data['controlled_id'], before['controlled_id'])
        author_actors.apply(data, {'op': 'control', 'target': 'character:case'})
        self.assertEqual(data['controlled_id'], 'case')
        self.assertIsNone(data['world']['location'])
        self.assertEqual(scenes.view(data, 'case')['people'], {})
        self.assertEqual(scenes.owners(data)['suitcase'], 'tursom')
        for key in ('step', 'turn', 'memory', 'generations', 'items', 'components', 'relationships'):
            self.assertEqual(data[key], before[key])
        for who, person in before['characters'].items():
            self.assertEqual(data['characters'][who], person)
        author_actors.validate(data)

    def test_binding_does_not_delegate_or_follow_the_source(self):
        data = initial('tide')
        author_actors.apply(data, {'op': 'embody', 'id': 'echo', 'ref': 'character:city', 'control': True})
        self.assertEqual(data['controlled_id'], 'echo')
        self.assertEqual(data['characters']['echo']['capabilities'], [])
        self.assertEqual(scenes.view(data, 'echo')['sources'], {})
        self.assertNotIn('character:echo', data['components'])
        author_actors.apply(data, {'op': 'capability', 'who': 'echo', 'add': ['perception.Network'],
                                   'sources': ['harbor']})
        self.assertEqual(set(scenes.view(data, 'echo')['sources']), {'harbor'})
        self.assertEqual(set(scenes.view(data, 'city')['sources']), {'harbor', 'terminal'})
        self.assertIsNone(data['world']['location'])
        author_actors.validate(data)

    def test_embody_rejects_collisions_chains_and_private_input(self):
        data = initial()
        op = {'op': 'embody', 'id': 'echo', 'target': 'scene:street'}
        for extra in ({'id': 'anna'}, {'id': 'external'}, {'id': 'Bad'}, {'target': 'item:missing'},
                      {'target': 'character:echo'}, {'name': ' '}, {'control': 1}, {'profile': {}},
                      {'capabilities': ['economy.Wallet']}):
            self.reject(data, {**op, **extra})
        author_actors.apply(data, op)
        self.reject(data, {**op, 'id': 'second'})
        self.reject(data, {**op, 'id': 'second', 'target': 'character:echo'})
        self.reject(data, {**op, 'target': 'world'})

    def test_validate_stale_or_forged_bindings(self):
        data = initial()
        author_actors.apply(data, {'op': 'embody', 'id': 'echo', 'target': 'item:suitcase'})
        data['author']['avatars'] = {'echo': None}
        author_actors.validate(data)
        for bindings in ([], {'anna': 'world'}, {'absent': 'world'}, {'echo': 'character:echo'},
                         {'absent': None}, {'echo': 'item:missing'}, {'echo': 'world', 'anna': 'world'}):
            data['author']['avatars'] = bindings
            with self.subTest(bindings=bindings), self.assertRaises(ValueError):
                author_actors.validate(data)
        data['author']['avatars'] = {'echo': 'item:suitcase'}
        data['visitors']['echo'] = {}
        with self.assertRaises(ValueError):
            author_actors.validate(data)
        del data['visitors']['echo']
        del data['items']['suitcase']
        with self.assertRaises(ValueError):
            author_actors.validate(data)

    def test_capabilities_respect_pinned_libraries_and_direct_grants(self):
        data = initial('tide')
        op = {'op': 'capability', 'target': 'character:city'}
        for extra in ({'add': ['economy.Wallet']}, {'add': ['perception.Unknown']},
                      {'add': ['perception.Network']}, {'add': ['perception.Local']},
                      {'add': ['spatial.Located']}, {'add': ['spatial.Located'], 'scene': 'unknown'},
                      {'remove': ['perception.Network']}, {'sources': ['city']}, {'sources': ['absent']},
                      {'sources': ['harbor', 'harbor']}, {'sources': None}, {'scene': 'hall'}, {}):
            self.reject(data, {**op, **extra})
        remove = {'op': 'capability', 'who': 'harbor', 'remove': ['perception.Local']}
        self.reject(data, remove, '感知来源')
        author_actors.apply(data, {**op, 'sources': []})
        author_actors.apply(data, remove)
        self.reject(data, {**op, 'sources': ['harbor']})
        author_actors.apply(data, {**op, 'remove': ['perception.Network']})
        self.assertNotIn('observation_sources', data['characters']['city'])

    def test_location_and_local_are_independent_of_network(self):
        data = initial('tide')
        op = {'op': 'capability', 'who': 'city'}
        caps = ['perception.Local', 'spatial.Located']
        author_actors.apply(data, {**op, 'add': caps, 'scene': 'hall'})
        self.assertEqual(data['world']['location'], data['scenes']['hall']['name'])
        self.assertEqual(scenes.where(data, 'city'), 'hall')
        self.reject(data, {**op, 'scene': 'pier'})
        self.reject(data, {**op, 'remove': ['spatial.Located']}, '依赖')
        author_actors.apply(data, {**op, 'remove': caps})
        self.assertIsNone(data['world']['location'])
        self.assertNotIn('spatial', data['characters']['city'])
        self.assertEqual(data['characters']['city']['observation_sources'], ['harbor', 'terminal'])

    def test_seed_defaults_preserve_existing_values_and_order(self):
        data = initial()
        author_actors.apply(data, {'op': 'embody', 'id': 'echo', 'target': 'world'})
        before = deepcopy(data['characters']['echo'])
        op = {'op': 'capability', 'who': 'echo'}
        caps = ['anatomy.Hands', 'inventory.Carrier', 'biology.Body']
        self.reject(data, {**op, 'add': ['anatomy.Hands']}, '依赖')
        author_actors.apply(data, {**op, 'add': caps})
        actor = data['characters']['echo']
        self.assertEqual(actor['hands'], {'left': None, 'right': None})
        self.assertEqual(actor['inventory'], [])
        self.assertEqual(actor['body']['stamina']['capacity'], 100)
        actor['body']['stamina']['current'] = 17
        author_actors.apply(data, {**op, 'add': ['economy.Wallet']})
        actor = data['characters']['echo']
        self.assertEqual(actor['capabilities'], [*caps, 'economy.Wallet'])
        self.assertEqual(actor['body']['stamina']['current'], 17)
        self.assertEqual(actor['cash'], 0)
        self.reject(data, {**op, 'remove': ['biology.Body']})
        actor['body']['stamina']['current'] = None
        author_actors.apply(data, {**op, 'remove': [*caps, 'economy.Wallet']})
        self.assertEqual(data['characters']['echo'], before)

    def test_no_silent_loss_of_items_relationships_or_fields(self):
        data = initial()
        data['characters']['anna']['hands']['left'] = 'cigarette'
        op = {'op': 'capability', 'who': 'anna'}
        for names in (['anatomy.Hands'], ['inventory.Carrier'], ['inventory.Carrier', 'anatomy.Hands'],
                      ['spatial.Located', 'perception.Local'], ['social.Relations'], ['economy.Wallet'],
                      ['psychology.Mind', 'psychology.Mind'], ['perception.Network']):
            self.reject(data, {**op, 'remove': names})
        self.reject(data, {**op, 'sources': ['tursom']})
        self.reject(data, {**op, 'add': ['perception.Network'], 'cash': 0})
        self.reject(data, {**op, 'remove': ['economy.Wallet'], 'add': ['economy.Wallet']})

    def test_control_only_cancels_target_pose_and_never_adds_a_step(self):
        data = initial()
        author_actors.apply(data, {'op': 'embody', 'id': 'echo', 'target': 'scene:cafe'})
        author_actors.apply(data, {'op': 'capability', 'who': 'echo', 'scene': 'cafe',
                                   'add': ['spatial.Located', 'anatomy.Pose']})
        scenes.schedule(data, [{'scene': 'cafe', 'kind': 'pose', 'target': 'echo', 'after': 3, 'value': '等待'},
                               {'scene': 'street', 'kind': 'pose', 'target': 'anna', 'after': 5, 'value': '回头'},
                               {'scene': 'cafe', 'kind': 'lighting', 'after': 6, 'value': '明亮'}])
        keep = deepcopy(data['pending'][1:])
        for cap in ('spatial.Located', 'anatomy.Pose'):
            self.reject(data, {'op': 'capability', 'who': 'echo', 'remove': [cap]}, 'pose')
        author_actors.apply(data, {'op': 'control', 'who': 'echo'})
        self.assertEqual(data['pending'], keep)
        self.assertEqual(data['world']['location'], data['scenes']['cafe']['name'])
        self.assertEqual(data['step'], 0)
        self.assertEqual(data['world']['elapsed_minutes'], 0)
        for who in ('echo', 'absent', 'scene:cafe'):
            self.reject(data, {'op': 'control', 'who': who})
        self.reject(data, {'op': 'other', 'who': 'anna'})
