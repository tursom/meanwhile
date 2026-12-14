"""Archetypes across authoring, snapshot validation and local timeline turns."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import scenes
import setting
import state
import timeline
from type_modules import reflect
from type_system.sdk import Module


def turn(**operations):
    return {'input': '调度', 'narration': '收到回执。', 'minutes': 1, **operations}


class ArchetypesTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        timeline.schema(self.db)

    def empty_story(self):
        config = setting.Story.model_validate({
            'name': '信号', 'world': 'empty', 'cast': {'hub': 'civic'}, 'initial_control': 'hub',
            'default_start': 'start', 'starts': {'start': {}},
        })
        self.enterContext(patch.object(setting, 'story', return_value=config))
        self.enterContext(patch.object(setting, 'world', return_value=setting.World(name='空域')))
        return config

    def test_unconfigured_actor_has_no_implied_capabilities(self):
        config = self.empty_story()
        data = state.initial(story_id='signal')
        actor = data['characters']['hub']
        self.assertEqual(actor, state.character(actor['profile']))
        self.assertEqual(data['scenes'], {})
        timeline.start(self.db, data)
        self.assertEqual(timeline.load(self.db, timeline.play(self.db, turn())), state.advance(data, turn()))
        config.starts['start'].characters['hub'] = {'cash': 0}
        with self.assertRaisesRegex(ValueError, 'cash'):
            state.initial(story_id='signal')

    def test_city_turn_and_switch(self):
        data = state.initial(story_id='tide')
        entries = reflect(data)['entries']
        self.assertIn('world.Grid', entries['world.City']['dependencies'])
        self.assertIn('world.City', entries['perception.Network']['usages'])
        self.assertEqual(set(scenes.view(data, 'city')['sources']), {'harbor', 'terminal'})
        terminal = state.switch_control(data, 'terminal')
        self.assertEqual(terminal['world']['location'], '车站大厅')
        self.assertIsNone(state.switch_control(terminal, 'city')['world']['location'])
        timeline.start(self.db, data)
        edit = turn(components={'character:city': {'world.Grid': {'reserve': {'decrease': 5}}}})
        node = timeline.play(self.db, edit)
        for step, level in [(0, 72), (node, 67)]:
            snapshot = timeline.load(self.db, step)
            self.assertEqual(snapshot['components']['character:city']['world.Grid']['reserve'], level)
            self.assertNotIn('spatial', snapshot['characters']['city'])

    def test_invalid_edits_cannot_grant_capabilities(self):
        data = state.initial(story_id='tide')
        for edit in ({'body': {}}, {'hands': {}}, {'pose': ''}, {'inventory': []}, {'mind': {}},
                     {'capabilities': ['economy.Wallet']}, {'archetype': 'core.Entity'}, {'observation_sources': []}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                state.advance(data, turn(changes={'characters': {'city': edit}}))
        for payer, receiver in [('external', 'city'), ('city', 'external')]:
            with self.assertRaisesRegex(ValueError, 'Wallet'):
                state.advance(data, turn(payments=[{'from': payer, 'to': receiver, 'amount': 1, 'reason': '转账'}]))
        with self.assertRaisesRegex(ValueError, 'changes.relationships'):
            state.advance(data, turn(changes={'relationships': {'city->harbor': {
                'identity': '朋友', 'impressions': [], 'promises': []}}}))

    def test_package_actor_and_pinned_defaults(self):
        config = self.empty_story()
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(setting, 'TYPE_PACKAGES', folder))
        package = Module('union', '1.0.0')
        power = package.property('power', 'std.Percentage', '储备')
        resource = package.component('Grid', reserve=power)
        config.default_archetype = package.archetype('State', capabilities=['economy.Wallet'],
                                                     components={resource: {'reserve': 12}})
        config.type_packages = ['union']
        package.compile(folder / 'union.ir.json')
        data = state.initial(story_id='signal')
        timeline.start(self.db, data)
        self.assertEqual(data['characters']['hub']['cash'], 0)
        self.assertNotIn('hands', data['characters']['hub'])
        with patch.object(setting, 'load_type_packages', side_effect=AssertionError('must use pinned registry')):
            node = timeline.play(self.db, turn(payments=[{'from': 'external', 'to': 'hub', 'amount': 5, 'reason': '税收'}]))
            result = timeline.load(self.db, node)
        self.assertEqual(result['characters']['hub']['cash'], 5)
        self.assertEqual(reflect(result)['entries']['union.State']['definition']['components'][resource]['reserve'], 12)

    def test_reject_invalid_declarations(self):
        for caps in (['biology.Unknown'], ['anatomy.Hands'], ['perception.Local'], ['economy.Wallet'] * 2):
            with self.subTest(caps=caps), self.assertRaises(ValueError):
                setting.Archetype(capabilities=caps)
        config = self.empty_story()
        for key, attrs in [('world.Misplaced', {}), ('story.Unknown', {'components': {'story.Bad': {}}})]:
            config.archetypes = {key: setting.Archetype(**attrs)}
            with self.subTest(key=key), self.assertRaises(ValueError):
                setting.type_definitions(config)
