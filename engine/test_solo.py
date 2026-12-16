"""Leadless stories, from authoring through local timeline reads and turns."""
from functools import partial
import unittest
from unittest.mock import patch

import yaml

import blocks
import creation
import resource_catalog
import setting
import state
from test_package_fixtures import manifest, manifest_for, resource
from native_db import temporary
import timeline


def solo():
    return {
        'name': '独行', 'world': 'fantasy', 'initial_control': 'traveler',
        'cast': {'traveler': 'shared.tursom'}, 'default_start': '开篇',
        'starts': {'开篇': {'scene': 'porch', 'characters': {'traveler': {}}}},
    }


def install_story(case, slug, manifest, **packages):
    """Resolve a private package without populating the process-wide setting caches."""
    name = manifest['id']
    load = partial(resource_catalog.load, overrides={name: manifest, **packages})
    catalog = load([name])
    config = setting.resolve_story(slug, catalog)
    world = setting.resolve_world(config.world, catalog)
    entry = next(r for r in manifest['resources'] if r['type'] == 'narrative.Story' and r['data']['slug'] == slug)
    world_ref = entry['data']['world']

    def assemble(names):
        # Freeze the current authoring edits on each new start, not on later reads.
        data = config.model_dump(mode='json', exclude_defaults=True, exclude={'content'})
        entry['data'] = {**data, 'slug': slug, 'world': world_ref}
        return load(names)

    case.enterContext(patch.object(resource_catalog, 'load', assemble))
    case.enterContext(patch.object(setting, 'story', return_value=config))
    case.enterContext(patch.object(setting, 'world', return_value=world))
    return config


def edit_story(case, slug, **packages):
    name, = setting.story(slug).content
    return install_story(case, slug, manifest_for(name), **packages)


def install_eye_rewrites(case, examples):
    example = yaml.safe_load((examples / 'eye-rewrites.yaml').read_text(encoding='utf-8'))
    return install_story(case, 'eye-rewrites', example)


class SoloTest(unittest.TestCase):
    def install(self, slug, data):
        story = resource('solo.Story', 'narrative.Story', {**data, 'slug': slug, 'world': 'fantasy.World'})
        install_story(self, slug, manifest('solo', story, builtins=('narrative', 'fantasy', 'shared')))

    def test_form_round_trip(self):
        config = setting.Story.model_validate(solo())
        self.assertEqual(config.starts['开篇'].relationships, {})
        data = solo()
        data['starts']['开篇']['relationships'] = {}
        self.assertEqual(setting.Story.model_validate(data), config)
        self.assertEqual(setting.Story.model_validate(config.model_dump(mode='json')), config)
        self.assertEqual(creation.questionnaire(config, '开篇')['player'], 'shared.tursom')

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
        self.install('solo', solo())
        initial = state.initial(story_id='solo')
        self.assertEqual(initial['controlled_id'], 'traveler')
        self.assertEqual(set(initial['characters']), {'traveler'})
        self.assertEqual(initial['relationships'], {})

        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, initial)
        turn = {'input': '出发', 'narration': '走上小道。', 'minutes': 1, 'routes': {'traveler': ['trail']}}
        view = timeline.reader(db, 0)
        preview = blocks.View(view.preview(turn), db._call('read', node=0, section='private'))
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected global read')):
            self.assertEqual(view.window(context=True)['relationships'], {})
            self.assertEqual(preview.window()['characters']['traveler']['spatial']['scene'], 'trail')
            node = timeline.play(db, turn)
        self.assertEqual(timeline.load(db, node), state.advance(initial, turn))

    def test_cast_without_lead(self):
        data = solo()
        data['cast']['keeper'] = 'shared.anna'
        data['starts']['开篇']['characters']['keeper'] = {}
        self.install('ensemble', data)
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
