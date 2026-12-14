"""Cross-save visits rebuild only the source's native capabilities."""

from copy import deepcopy
from types import SimpleNamespace
import unittest

import state
import visits


def invite(target, source, who, *, mode='guest', memories=False, items=()):
    args = SimpleNamespace(source='来源', who=who, alias='guest', mode=mode,
                           memories=memories, relationship=False, item=items)
    return visits.arrive(target, source, 0, args)


class VisitsTest(unittest.TestCase):
    def test_network_rebuilt_without_grants_components_or_private_state(self):
        source = state.initial(story_id='tide', control='harbor')
        source['characters']['city'].update(knowledge=['通告'], intentions=['私有计划'])
        target = state.initial(story_id='herbalist')
        before = deepcopy(source)
        for mode, memories in [('guest', False), ('travel', False), ('travel', True)]:
            with self.subTest(mode=mode, memories=memories):
                result = invite(target, source, 'city', mode=mode, memories=memories)
                guest = result['characters']['guest']
                self.assertEqual(guest['archetype'], 'world.City')
                self.assertEqual(guest['capabilities'], source['characters']['city']['capabilities'])
                self.assertEqual(guest['observation_sources'], [])
                self.assertEqual(guest['knowledge'], ['通告'] if memories else [])
                self.assertEqual(guest['intentions'], [])
                self.assertNotIn('character:guest', result['components'])
                self.assertEqual(result['visitors']['guest']['brought_items'], [])
                self.assertFalse({'inventory', 'pose', 'spatial', 'cash', 'body', 'mind'} & guest.keys())
                self.assertNotIn('guest', visits.depart(result, 'guest')['characters'])
        self.assertEqual(source, before)
        self.assertNotIn('guest', target['characters'])
        with self.assertRaisesRegex(ValueError, '不属于'):
            invite(target, source, 'city', mode='travel', items=['cargo'])

    def test_remote_observation_is_not_a_landing_site(self):
        target = state.initial(story_id='tide')
        source = state.initial(story_id='tide', control='terminal')
        with self.assertRaisesRegex(ValueError, '位置'):
            invite(target, source, 'harbor')
        self.assertNotIn('spatial', invite(target, source, 'city')['characters']['guest'])
        target = state.switch_control(target, 'terminal')
        result = invite(target, source, 'harbor', mode='travel', memories=True)
        guest = result['characters']['guest']
        self.assertEqual(guest['spatial']['scene'], 'hall')
        self.assertNotIn('pose', guest)
        self.assertNotIn('knowledge', guest)
        result['characters']['city']['observation_sources'].append('guest')
        departed = visits.depart(result, 'guest')
        self.assertEqual(departed['characters']['city']['observation_sources'], ['harbor', 'terminal'])

    def test_travel_item_does_not_carry_private_or_reference_extensions(self):
        source = state.initial('春节')
        key = 'polar_bear_doll'
        source['items'][key]['extensions'] = {
            audience: {'type': 'core.Text', 'label': '标记', 'value': '记号', 'audience': audience}
            for audience in ('hidden', 'self', 'observable', 'public')}
        source['items'][key]['extensions']['link'] = {
            'type': 'core.CharacterRef', 'label': '关联', 'value': 'anna', 'audience': 'public'}
        result = invite(state.initial(story_id='herbalist'), source, 'anna', mode='travel', items=[key])
        self.assertEqual(set(result['items']['guest__' + key]['extensions']), {'observable', 'public'})
