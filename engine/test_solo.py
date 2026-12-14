"""Leadless stories, from authoring through local timeline reads and turns."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

import blocks
import creation
import setting
import state
import timeline


def solo():
    return {
        'name': '独行', 'world': 'fantasy', 'initial_control': 'traveler',
        'cast': {'traveler': 'tursom'}, 'default_start': '开篇',
        'starts': {'开篇': {'scene': 'porch', 'characters': {'traveler': {}}}},
    }


class SoloTest(unittest.TestCase):
    def test_form_round_trip(self):
        config = setting.Story.model_validate(solo())
        self.assertEqual(config.starts['开篇'].relationships, {})
        data = solo()
        data['starts']['开篇']['relationships'] = {}
        self.assertEqual(setting.Story.model_validate(data), config)
        self.assertEqual(setting.Story.model_validate(config.model_dump(mode='json')), config)
        self.assertEqual(creation.questionnaire(config, '开篇')['player'], 'tursom')

    def test_invalid_cast_and_relationship(self):
        for changes in ({'cast': {}}, {'initial_control': 'missing'}, {'lead': 'traveler'},
                        {'lead': 'missing'}, {'lead': ''}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                setting.Story.model_validate({**solo(), **changes})
        data = solo()
        data['starts']['另一路'] = {**data['starts']['开篇'], 'relationships': {'a->b': {'affection': 0}}}
        with self.assertRaisesRegex(ValueError, r'starts\.另一路\.relationships'):
            setting.Story.model_validate(data)

    def test_solo_local_turn(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(setting, 'STORIES', folder))
        setting.story.cache_clear()
        self.addCleanup(setting.story.cache_clear)
        (folder / 'solo.yaml').write_text(yaml.safe_dump(solo()), encoding='utf-8')
        initial = state.initial(story_id='solo')
        self.assertEqual(initial['controlled_id'], 'traveler')
        self.assertEqual(set(initial['characters']), {'traveler'})
        self.assertEqual(initial['relationships'], {})

        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, initial)
        turn = {'input': '出发', 'narration': '走上小道。', 'minutes': 1, 'routes': {'traveler': ['trail']}}
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected global read')):
            view = timeline.reader(db, 0)
            self.assertEqual(view.window(context=True)['relationships'], {})
            self.assertEqual(view.preview(turn)['characters']['traveler']['spatial']['scene'], 'trail')
            node = timeline.play(db, turn)
        self.assertEqual(timeline.load(db, node), state.advance(initial, turn))

    def test_cast_without_lead(self):
        data = solo()
        data['cast']['keeper'] = 'anna'
        data['starts']['开篇']['characters']['keeper'] = {}
        with patch.object(setting, 'story', return_value=setting.Story.model_validate(data)):
            initial = state.initial(story_id='ensemble', control='keeper')
            self.assertEqual(initial['controlled_id'], 'keeper')
            self.assertEqual(initial['relationships'], {})

    def test_initial_relationships_are_not_invariants(self):
        config = setting.story('herbalist')
        initial = state.initial(story_id='herbalist')
        pair = 'keeper->traveler'
        self.assertEqual(set(initial['relationships']), {pair})
        for key, value in config.starts[config.default_start].relationships[pair].items():
            self.assertEqual(initial['relationships'][pair][key], value)
        self.assertEqual(state.normalize({**initial, 'relationships': {}})['relationships'], {})
