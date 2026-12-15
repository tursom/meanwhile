"""Endpoint observations: exact structure, directional property commitments."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import scenes
from state import advance, initial
from test_nightbus import measure, walk
from test_type_modules import turn


class Recorder:
    def __init__(self):
        self.structure = {}
        self.facts = {}

    @staticmethod
    def put(storage, key, result, dependencies):
        if isinstance(key, str):
            key = (key,)
        assert isinstance(key, tuple) and all(isinstance(part, str) for part in key)
        assert key not in storage
        storage[key] = json.dumps([result, dependencies], sort_keys=True, allow_nan=False, ensure_ascii=False)

    def record(self, producer, key, result, dependencies=()):
        assert producer == 'scene'
        self.put(self.structure, key, result, dependencies)

    def observe(self, key, result, dependencies=()):
        self.put(self.facts, key, result, dependencies)

    def accepts(self, candidate):
        return self.structure == candidate.structure and self.facts.items() <= candidate.facts.items()


def project(before, after, who='tursom'):
    recorder = Recorder()
    observable = scenes.trial_observation(before, after, who, recorder)
    return observable, recorder


def reading(value, audience='observable'):
    return dict(type='core.Integer', label='刻度', audience=audience, value=value)


class TrialObservationsTest(unittest.TestCase):
    def test_double_flash_preserves_location_not_unchanged_text(self):
        start = initial(story_id='automatic-door', seed=1)
        route = walk('hall', 'nursery', 'skylight')
        route['routes']['attendant'] = route['routes']['passenger']
        base = advance(start, route)
        for distance in (6, 12, 18):
            action = measure('Pulse', 'skylight', distance=distance)

            def run(**edits):
                return project(base, advance(base, {**action, **edits}), 'passenger')

            with self.subTest(distance=distance):
                data, plan = run()
                self.assertEqual(data, {})  # The receiver is not an observer-facing property.
                self.assertEqual(plan.facts, {})
                data, late = run(changes={'characters': {'attendant': {'pose': '俯身看记录纸'}}})
                self.assertEqual(data, {'people': {'attendant': '俯身看记录纸'}})
                self.assertTrue(plan.accepts(late))
                self.assertFalse(late.accepts(plan))
                self.assertFalse(late.accepts(run(changes={'characters': {'attendant': {'pose': '站直'}}})[1]))
                self.assertFalse(plan.accepts(run(routes={'attendant': ['nursery']})[1]))
                anchor = {'spatial': {'anchor': 'lamp'}}
                self.assertFalse(plan.accepts(run(changes={'characters': {'attendant': anchor}})[1]))

    def test_only_changed_authorized_cells_are_delivered(self):
        def edit(state, **extensions):
            return advance(state, turn(changes={'scenes': {'street': {'extensions': extensions}}}))

        base = edit(initial(seed=1), dial=reading(1), extra=reading(2))
        probe = edit(base, dial={'value': 3}, secret=reading(727, audience='hidden'),
                     ticket=dict(type='core.ItemRef', label='失物', audience='public', value='cigarette'))
        data, plan = project(base, probe)
        self.assertEqual(data, {'extensions': {'dial': 3}})
        self.assertEqual(len(plan.facts), 1)
        self.assertNotIn('secret', str(plan.facts))
        self.assertNotIn('ticket', str(plan.facts))
        candidate = edit(probe, extra={'value': 4}, another=reading(5))
        self.assertTrue(plan.accepts(project(base, candidate)[1]))
        self.assertFalse(plan.accepts(project(base, edit(probe, dial={'value': 4}))[1]))
        self.assertFalse(plan.accepts(project(base, edit(probe, dial=None))[1]))
        self.assertFalse(plan.accepts(project(base, base)[1]))
        self.assertEqual(scenes.view(probe, 'tursom')['extensions'], {'dial': 3, 'extra': 2})

    def test_type_removal_empty_and_whole_replacement(self):
        base = initial(seed=1)
        room = base['scenes']['street']
        room['extensions'] = {'dial': dict(reading(1), importance='normal', remaining_minutes=None)}
        room['details'] = {'sign': '原文', 'other': '不变'}
        changed = deepcopy(base)
        room = changed['scenes']['street']
        room['extensions']['dial'].update(type='core.Boolean', value=True)
        del room['details']['sign']
        room['menu'] = {}
        data, plan = project(base, changed)
        self.assertIs(data['extensions']['dial'], True)
        self.assertEqual(data['removed'], [['details', 'sign']])
        self.assertEqual(data['menu'], {})
        self.assertEqual(len(plan.facts), 3)
        for field, replacement in [('menu', None), ('menu', {'tea': 1}), ('details', {'sign': ''})]:
            final = deepcopy(changed)
            final['scenes']['street'][field] = replacement
            self.assertFalse(plan.accepts(project(base, final)[1]))
        room['menu'] = {'tea': 1}
        _, replacement = project(base, changed)
        room['menu']['water'] = 2
        self.assertFalse(replacement.accepts(project(base, changed)[1]))

    def test_direct_sources_are_distinct_and_do_not_grant_private_facts(self):
        base = initial(seed=1)
        hub = base['characters']['tursom']
        hub['capabilities'].remove('perception.Local')
        hub['observation_sources'] = ['anna', 'back']
        base['characters']['back'] = deepcopy(base['characters']['anna'])
        base['characters']['back']['inventory'] = []
        base['generations']['character:back'] = 1
        final = deepcopy(base)
        final['characters']['anna'].update(pose='向东', cash=90123)
        data, plan = project(base, final)
        self.assertEqual(data, {'sources': {k: {'people': {'anna': '向东'}} for k in ('anna', 'back')}})
        self.assertEqual(len(plan.facts), 2)
        for source in ('anna', 'back'):
            revoked = deepcopy(final)
            revoked['characters']['tursom']['observation_sources'].remove(source)
            delta, candidate = project(base, revoked)
            self.assertEqual(delta['removed'], [['sources', source]])
            self.assertFalse(plan.accepts(candidate))
        changed = deepcopy(final)
        changed['characters']['tursom']['spatial']['anchor'] = 'doorstep'
        self.assertFalse(plan.accepts(project(base, changed)[1]))

    def test_incarnations_item_placement_and_reach_are_not_display_text(self):
        base = advance(initial(seed=1), turn(changes={'items': {'box': {'name': '箱子'}}}))
        _, plan = project(base, base)
        departed = advance(base, turn(routes={'tursom': ['cafe']}))
        self.assertFalse(plan.accepts(project(base, departed)[1]))
        for ref in ('character:anna', 'character:tursom', 'scene:street', 'facility:street:doorstep',
                    'item:box', 'passage:front'):
            candidate = deepcopy(base)
            candidate['generations'][ref] += 1
            data, result = project(base, candidate)
            self.assertEqual(data, {})
            self.assertFalse(plan.accepts(result), ref)
        location = dict(scene='street', relation='on', anchor='doorstep')
        moved = advance(base, turn(changes={'items': {'box': {'location': location}}}))
        self.assertEqual(scenes.view(base, 'tursom'), scenes.view(moved, 'tursom'))
        self.assertFalse(plan.accepts(project(base, moved)[1]))
        for changes in ({'passages': {'front': {'door': 'open'}}},
                        {'scenes': {'street': {'environment': {'lighting': '昏暗'}}}},
                        {'items': {'new': {'name': '箱子'}}}):
            self.assertFalse(plan.accepts(project(base, advance(base, turn(changes=changes)))[1]))

    def test_new_feed_and_graph_signals_keep_their_own_origins(self):
        base = initial(seed=1)
        base['characters']['tursom']['capabilities'].remove('perception.Local')

        def receive(origin, **extra):
            rule = dict(kind='signal', message='铃声', projection='sound', source='scene:' + origin,
                        target='core.Scene', reach=1)
            changes = {'scenes': {'street': {'extensions': dict(dial=reading(3), **extra)}}}
            state = advance(base, turn(graph={'rules': {'bell': rule}}, changes=changes))
            state['characters']['tursom']['observation_sources'] = ['anna']
            return project(base, state)

        data, plan = receive('cafe')
        self.assertEqual(data['sources']['anna']['signals'][0]['message'], '铃声')
        self.assertNotIn('scene:cafe', str(data))
        self.assertTrue(plan.accepts(receive('cafe', extra=reading(5))[1]))
        same, different = receive('supermarket')
        self.assertEqual(data, same)
        self.assertFalse(plan.accepts(different))

    def test_equal_sounds_from_different_rooms_and_unknown_projection(self):
        base = initial(seed=1)

        def sound(room):
            noise = dict(noise='铃声', noise_range=1)
            return advance(base, turn(changes={'scenes': {room: {'environment': noise}}}))

        left, right = (project(base, sound(k)) for k in ('cafe', 'supermarket'))
        self.assertEqual(left[0], {'heard': ['铃声']})
        self.assertEqual(left[0], right[0])
        self.assertFalse(left[1].accepts(right[1]))
        original = scenes._room_view

        def future(state, *args, **kwargs):
            return dict(original(state, *args, **kwargs), future={'value': state['step']})

        with patch.object(scenes, '_room_view', future):
            _, plan = project(base, base)
            self.assertFalse(plan.accepts(project(base, advance(base, turn()))[1]))
