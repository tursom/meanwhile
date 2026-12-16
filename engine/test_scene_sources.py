import unittest
from unittest.mock import patch

from observation import ObserverContext, observation_sources
from projection import panel, turn_projection
import scenes
import setting
from state import advance, initial, switch_control
from test_solo import install_story, manifest_for
import views
from worldgraph import WorldGraph


def play(state, **edits):
    return advance(state, {'input': '观察', 'minutes': 1, 'narration': '静候。', **edits})


class SceneSourcesTest(unittest.TestCase):
    def setUp(self):
        package = manifest_for('saint_petersburg')
        self.config = config = install_story(self, 'old-town', package)
        layout = setting.world(config.world).layout
        self.map_data = next(r['data'] for r in package['resources'] if r['id'] == layout)
        # This fixture tests a bare hub and explicit sensor fields, not human recognition.
        config.recognition = None
        self.map_data['scenes']['cafe'].get('extensions', {}).pop('visual_mark', None)
        config.creation = {}
        config.cast.update(dict.fromkeys(('back', 'far', 'spare'), config.cast['anna']))
        local = ['spatial.Located', 'perception.Local']
        config.archetypes.update({
            'story.Hub': setting.Archetype(capabilities=['perception.Network']),
            'story.Camera': setting.Archetype(capabilities=local),
            'story.Relay': setting.Archetype(capabilities=[*local, 'perception.Network', 'anatomy.Pose',
                                                           'inventory.Carrier', 'economy.Wallet']),
        })
        config.cast_archetypes = {'tursom': 'story.Hub', 'anna': 'story.Relay', 'back': 'story.Camera',
                                  'far': 'story.Camera', 'spare': 'core.Entity'}
        self.hub = config.archetypes['story.Hub']
        self.start = config.starts[config.default_start] = setting.Start(
            scene='street', characters={
                'tursom': {'observation_sources': ['anna', 'back']},
                'anna': {'observation_sources': ['far'], 'cash': 8239, 'inventory': ['key'], 'pose': '灯光闪烁'},
                'back': {'spatial': {'scene': 'cafe'}}, 'far': {'spatial': {'scene': 'classroom'}}},
            items={'key': {'name': '私钥'}, 'book': {'name': '书', 'location': {'scene': 'cafe', 'relation': 'at'}},
                   'note': {'name': '纸条', 'location': {'target': 'book', 'relation': 'inside'}}})

    def test_seed_without_default_or_position(self):
        state = initial()
        self.assertNotIn('spatial', state['characters']['tursom'])
        self.assertIsNone(scenes.where(state, 'tursom'))
        self.assertIsNone(state['world']['location'])
        self.assertEqual(scenes.where(state, 'anna'), 'street')
        self.assertEqual(scenes.where(state, 'back'), 'cafe')
        self.start.scene = None
        with self.assertRaises(ValueError):
            initial()
        self.start.characters['anna']['spatial'] = {'scene': 'street'}
        state = initial()
        camera = switch_control(state, 'back')
        self.assertEqual(camera['world']['location'], state['scenes']['cafe']['name'])
        bare = play(switch_control(camera, 'spare'))
        self.assertIsNone(bare['world']['location'])
        self.assertEqual(set(bare['characters']['spare']), {'profile', 'archetype', 'capabilities', 'extensions'})
        self.assertEqual(scenes.view(bare, 'spare')['people'], {})
        self.assertEqual(turn_projection(bare)[0], ['character:spare'])
        self.assertNotIn('None', views.render(bare))
        self.assertEqual(panel(bare), [])

    def test_no_map_no_default(self):
        self.config.cast_archetypes = dict.fromkeys(self.config.cast, 'core.Entity')
        self.config.starts[self.config.default_start] = setting.Start()
        self.map_data.clear()
        state = initial()
        self.assertEqual(state['scenes'], {})
        self.assertEqual(state['passages'], {})
        state = play(state)
        self.assertIsNone(state['world']['location'])
        self.assertEqual(scenes.view(state, 'tursom')['sources'], {})
        self.assertIn('静候。', views.render(state))

    def test_unlocated_carriers_are_not_in_the_same_room(self):
        self.hub.capabilities.append('inventory.Carrier')
        self.config.cast_archetypes['spare'] = 'story.Hub'
        self.start.items['badge'] = {'name': '徽章'}
        self.start.characters['tursom']['inventory'] = ['badge']
        state = play(initial())
        self.assertIsNone(scenes.item_rooms(state)['badge'])
        for destination in ({}, {'spare': {'inventory': ['badge']}}):
            with self.subTest(destination=destination), self.assertRaises(ValueError):
                play(state, changes={'characters': {'tursom': {'inventory': []}, **destination}})

    def test_source_validation(self):
        state = initial()
        for invalid in ('anna', None, [1], ['unknown'], ['tursom'], ['anna', 'anna'], ['spare']):
            state['characters']['tursom']['observation_sources'] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                scenes.validate(state)
        state['characters']['spare']['spatial'] = {'scene': 'cafe'}
        with self.assertRaises(ValueError):
            scenes.view(state, 'tursom')

    def test_direct_grants_keep_room_and_private_data_separate(self):
        ref = {'type': 'core.ItemRef', 'label': '目标', 'audience': 'public'}
        state = play(initial(), changes={'scenes': {
            'street': {'extensions': {'ticket': dict(ref, value='key')}, 'details': {'sign': '招牌'}},
            'cafe': {'environment': {'noise': '铃声', 'noise_range': 1},
                     'extensions': {'cover': dict(ref, value='book'), 'inside': dict(ref, value='note')}}},
            'characters': {'anna': {'extensions': {'token': {'type': 'core.Text', 'label': '密文',
                                                             'value': '机密', 'audience': 'self'}}}}})
        self.assertEqual(observation_sources(state, 'tursom'), {'anna': 'street', 'back': 'cafe'})
        data = scenes.view(state, 'tursom')
        self.assertIsNone(data['scene'])
        self.assertIsNone(data['environment'])
        for field in ('people', 'positions', 'items', 'details', 'heard', 'exits', 'extensions'):
            self.assertFalse(data[field])
        street, cafe = data['sources']['anna'], data['sources']['back']
        self.assertEqual(street['people'], {'anna': '灯光闪烁'})
        self.assertEqual(street['heard'], ['铃声'])
        self.assertEqual(street['details'], {'sign': '招牌'})
        self.assertEqual(street['extensions'], {})
        self.assertEqual(scenes.view(state, 'anna')['extensions'], {'ticket': 'key'})
        self.assertEqual(cafe['items'], {'book': '书'})
        self.assertEqual(cafe['extensions'], {'cover': 'book'})
        self.assertEqual(cafe['environment']['noise'], '铃声')
        self.assertNotIn('sources', street)
        self.assertEqual(set(ObserverContext(state, 'tursom').people), {'anna', 'back'})
        rows = panel(state)
        self.assertFalse({'cash', 'ticket', 'token', 'inside'} & {r['key'] for r in rows})
        self.assertIn('书', [r['value'] for r in rows])
        self.assertIn(street['name'], next(r['group'] for r in rows if r['key'] == 'pose'))
        text = views.render(state)
        self.assertIn('灯光闪烁', text)
        self.assertIn(state['scenes']['cafe']['name'], text)
        for hidden in ('8,239', '私钥', '纸条', '机密', state['scenes']['classroom']['name']):
            self.assertNotIn(hidden, text)

    def test_position_does_not_grant_senses_and_sources_do_not_grant_reach(self):
        self.hub.capabilities.extend(['inventory.Carrier', 'anatomy.Expression'])
        state = initial()
        for invalid in ({'routes': {'tursom': ['cafe']}}, {'changes': {'items': {'new': {'name': '新物'}}}},
                        {'changes': {'characters': {'tursom': {'gaze': 'spare'}}}},
                        {'changes': {'characters': {'tursom': {'inventory': ['book']}}}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                play(state, **invalid)
        self.hub.capabilities.append('spatial.Located')
        self.start.characters['tursom']['observation_sources'] = ['back']
        state = initial()
        self.assertEqual(scenes.where(state, 'tursom'), 'street')
        self.assertIsNone(scenes.view(state, 'tursom')['scene'])
        self.assertNotIn(state['world']['location'], views.render(state))
        self.assertNotIn('灯光闪烁', views.render(state))
        with self.assertRaises(ValueError):
            play(state, changes={'characters': {'tursom': {'inventory': ['book']}}})
        reached = play(state, routes={'tursom': ['cafe']}, changes={'characters': {'tursom': {'inventory': ['book']}}})
        self.assertEqual(scenes.owners(reached)['book'], 'tursom')

    def test_same_room_sources_do_not_share_visual_authority(self):
        state = initial()
        state['characters']['back']['spatial']['scene'] = 'street'
        state['components']['character:back'] = {'play.SensoryDeprivation': dict(sight='blocked')}
        for sources in (['anna', 'back'], ['back', 'anna']):
            state['characters']['tursom']['observation_sources'] = sources
            feeds = scenes.view(state, 'tursom')['sources']
            self.assertEqual(feeds['anna']['people']['anna'], '灯光闪烁')
            self.assertFalse(feeds['back']['people'])
            self.assertFalse(feeds['back']['positions'])
            self.assertFalse(feeds['back']['exits'])

    def test_signals_belong_to_the_recipient(self):
        state = initial()
        world = WorldGraph(state)
        targets = ('character:tursom', 'character:anna', 'scene:street', 'scene:cafe', 'scene:classroom')
        with patch.object(world, '_signals', {k: [{'target': k}] for k in targets}):
            data = scenes.view(state, 'tursom', world)
        self.assertEqual(data['signals'], [{'target': 'character:tursom'}])
        self.assertEqual(data['sources']['anna']['signals'], [{'target': 'scene:street'}])
        self.assertEqual(data['sources']['back']['signals'], [{'target': 'scene:cafe'}])

    def test_overlapping_local_and_remote_feeds(self):
        self.hub.capabilities.extend(['spatial.Located', 'perception.Local'])
        state = play(initial(), routes={'back': ['street']})
        self.assertNotIn('pose', state['characters']['back'])
        self.assertNotIn('gaze_scene', state['characters']['back'])
        self.assertNotIn('posture', state['characters']['back'])
        data = scenes.view(state, 'tursom')
        self.assertEqual(data['scene'], 'street')
        self.assertEqual(data['sources']['anna'], data['sources']['back'])
        self.assertEqual(data['people'], data['sources']['back']['people'])
        self.assertEqual(views.render(state).count('灯光闪烁'), 1)
        with self.assertRaises(ValueError):
            play(state, schedule=[{'scene': 'street', 'kind': 'pose', 'target': 'back', 'value': '抬头', 'after': 1}])
