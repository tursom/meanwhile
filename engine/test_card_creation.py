"""Sparse character cards and creation rules scoped to the selected actor."""

from functools import partial
import unittest
from unittest.mock import patch

import yaml

import creation
from profiles import Card
import resource_catalog
import setting
import state
from test_solo import edit_story, install_story


MINIMAL = {'schema_version': 1, 'id': 'signals.echo', 'identity': {'name': '回声'}}


class SparseCardTest(unittest.TestCase):
    def test_preset_and_shared_card_stay_sparse_in_snapshot(self):
        cards = {'signals.echo': MINIMAL, 'signals.receiver': {**MINIMAL, 'id': 'signals.receiver',
                                                               'identity': {'name': '接收端'}}}
        config = install_story(self, 'echo', {
            'id': 'signals', 'version': '1.0.0', 'requires': {'narrative': '1.0.0', 'fantasy': '1.0.0'},
            'resources': [
                {'id': 'signals.Story', 'type': 'narrative.Story', 'data': {
                    'slug': 'echo', 'name': '回声', 'world': 'fantasy.World', 'initial_control': 'speaker',
                    'cast': {'speaker': 'signals.echo', 'listener': 'signals.receiver'}, 'default_start': '开篇',
                    'default_archetype': 'core.Entity', 'starts': {'开篇': {'scene': 'porch'}},
                }},
                *({'id': key, 'type': 'narrative.Character', 'data': {'identity': card['identity']}}
                  for key, card in cards.items()),
            ],
        })
        snapshot = state.initial(story_id='echo')
        for instance, key in config.cast.items():
            person = snapshot['characters'][instance]
            self.assertEqual(person['profile'], cards[key])
            self.assertFalse({'body', 'mind', 'cash', 'inventory', 'skills', 'intimacy'} & person.keys())
        for entry in setting.profiles(snapshot):
            self.assertNotIn('intimacy_state', entry)

    def test_minimal_round_trip_context_and_export(self):
        card = Card.model_validate(MINIMAL)
        self.assertEqual(card.model_dump(exclude_unset=True), MINIMAL)
        self.assertIsNone(card.archetype)
        context = card.context('test:start', '玩家', 'speaker')
        self.assertEqual(context, {**MINIMAL, 'instance_id': 'speaker', 'origin_memories': []})
        exported = card.tavern()['data']
        self.assertEqual(yaml.safe_load(exported['description']), MINIMAL)
        self.assertEqual(exported['extensions'], {})
        self.assertEqual(exported['personality'], '')

    def test_partial_sections_and_validation(self):
        data = {**MINIMAL, 'archetype': 'story.Signal', 'portrayal': {'scenario': '{{user}}听到{{char}}'},
                'by_origin': {'test:start': ['初次启动'], 'other:start': ['另一条线']}}
        card = Card.model_validate(data)
        self.assertEqual(card.model_dump(exclude_unset=True), data)
        context = card.context('test:start', '玩家', 'speaker')
        self.assertEqual(context['portrayal'], {'scenario': '玩家听到回声'})
        self.assertEqual(context['origin_memories'], ['初次启动'])
        for invalid in ({'identity': {}}, {'identity': {'name': ' '}}, {'archetype': 1},
                        {'identity': {'name': '回声', 'age_approximate': True}}, {'appearance': {'height_cm': 10}},
                        {'speech': [{'language': 'zh', 'when': '启动', 'style': '简短'}]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                Card.model_validate({**MINIMAL, **invalid})


class ComponentCreationTest(unittest.TestCase):
    def setUp(self):
        self.config = edit_story(self, 'herbalist')
        self.origin = self.config.default_start
        self.config.definitions = {
            'types': {'story.Score': {'base': 'core.Integer', 'min': 0, 'max': 10},
                      'story.Tone': {'base': 'core.Enum', 'values': ['warm', 'cool']},
                      'story.Pitch': {'base': 'core.Decimal', 'places': 3, 'min': 0},
                      'story.Lock': {'base': 'core.Integer', 'operations': ['increase']}},
            'properties': {f'story.{key}': {'type': kind, 'label': key, 'audience': 'self'}
                           for key, kind in {'score': 'story.Score', 'tone': 'story.Tone', 'pitch': 'story.Pitch',
                                             'active': 'core.Boolean', 'name': 'core.Text', 'lock': 'story.Lock',
                                             'reserve': 'std.Resource', 'owner': 'core.CharacterRef'}.items()},
            'components': {'story.Signal': {'properties': {'power': 'story.score', 'color': 'story.tone',
                                                           'pitch': 'story.pitch', 'on': 'story.active', 'tag': 'story.name'}},
                           'story.Blocked': {'properties': {'lock': 'story.lock', 'fuel': 'story.reserve',
                                                            'owner': 'story.owner'}}},
        }
        self.config.creation = {k: setting.CreationField(field=f'components.story.Signal.{k}', label=k)
                                for k in ('power', 'color', 'pitch', 'on', 'tag')}

    def build(self, answers, **kwargs):
        return creation.build(self.config, self.origin, None, answers, 5, **kwargs)[1]

    def test_registry_controls_and_strict_answers(self):
        form = creation.questionnaire(self.config, self.origin)
        self.assertEqual(form['types'], {'power': 'Integer', 'color': 'Enum', 'pitch': 'Decimal',
                                         'on': 'Boolean', 'tag': 'Text'})
        self.assertEqual(form['controls']['power']['max'], 10)
        self.assertEqual(form['controls']['pitch']['places'], 3)
        questions = {q['id']: q for q in form['questions']}
        self.assertEqual([o['value'] for o in questions['color']['options']], ['warm', 'cool'])
        self.assertEqual([o['value'] for o in questions['on']['options']], ['true', 'false'])
        self.assertNotIn('components', self.build({}))
        answers = {'power': 0, 'color': 'cool', 'pitch': '0.012', 'on': False, 'tag': '声源'}
        edits = self.build(answers)
        self.assertEqual(edits, {'extensions': {}, 'components': {'story.Signal': answers}})
        person = {'extensions': {}}
        creation.apply({'story_id': 'herbalist', 'characters': {'traveler': person}}, edits)
        self.assertEqual(person, {'extensions': {}})
        for bad in ({'power': True}, {'power': 11}, {'power': {'increase': 1}}, {'color': 'other'},
                    {'on': 0}, {'pitch': '0.0001'}, {'pitch': 1.5}, {'tag': 'x' * 257}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.build(bad)

    def test_pinned_registry_not_live_story(self):
        pinned = setting.type_definitions(self.config)
        self.config.definitions['types']['story.Score']['max'] = 100
        self.assertEqual(creation.questionnaire(self.config, self.origin)['controls']['power']['max'], 100)
        with patch.object(setting, 'type_definitions', side_effect=AssertionError):
            form = creation.questionnaire(self.config, self.origin, definitions=pinned)
            self.assertEqual(form['controls']['power']['max'], 10)
            with self.assertRaises(ValueError):
                self.build({'power': 50}, definitions=pinned)
        self.assertIsNone(self.config.creation['power'].type)
        self.assertEqual(self.config.creation['color'].options, [])

    def test_reject_invalid_bindings_even_without_answers(self):
        for target, options in [('Missing.power', {}), ('Signal.missing', {}), ('Blocked.lock', {}),
                                ('Blocked.owner', {}), ('Blocked.fuel', {}), ('Signal.power', {'type': 'Text'}),
                                ('Signal.power', {'max': 12}), ('Signal.power', {'default': 15}),
                                ('Signal.color', {'options': ['other']})]:
            self.config.creation = {'q': setting.CreationField(field=f'components.story.{target}', label='q', **options)}
            with self.subTest(target=target, options=options), self.assertRaises(ValueError):
                creation.questionnaire(self.config, self.origin)
            with self.assertRaises(ValueError):
                self.build({})

    def test_start_overlay_and_control_switch(self):
        initial = {'power': 3, 'color': 'warm', 'pitch': '0.001', 'on': True, 'tag': '初始'}
        start = self.config.starts[self.origin]
        start.components = {'character:traveler': {'story.Signal': initial}}
        start.creation['color'] = setting.CreationField(field='components.story.Signal.color', label='颜色',
                                                       mode='fixed', default='cool')
        snap = state.initial(story_id='herbalist', control='keeper', answers={'power': 7, 'on': False})
        self.assertEqual(snap['controlled_id'], 'keeper')
        self.assertEqual(snap['components']['character:traveler']['story.Signal'],
                         {**initial, 'power': 7, 'on': False, 'color': 'cool'})
        self.assertNotIn('story.Signal', snap['components'].get('character:keeper', {}))
        self.assertEqual(initial['power'], 3)
        self.assertNotIn('color', creation.questionnaire(self.config, self.origin)['controls'])


class CreationCapabilitiesTest(unittest.TestCase):
    def setUp(self):
        self.config = setting.story('herbalist').model_copy(deep=True)
        self.card = Card.model_validate(MINIMAL)
        self.profile = {'identity': MINIMAL['identity']}
        signals = {'id': 'signals', 'version': '1.0.0', 'requires': {'narrative': '1.0.0'},
                   'resources': [{'id': self.card.id, 'type': 'narrative.Character', 'data': self.profile}]}
        load = partial(resource_catalog.load, overrides={'signals': signals})
        self.enterContext(patch.object(resource_catalog, 'load', load))
        self.config.content.append('signals')
        self.origin = self.config.default_start
        self.config.cast_archetypes['traveler'] = 'core.Entity'

    def build(self, **answers):
        return creation.build(self.config, self.origin, self.card.id, answers, None)

    def test_unavailable_questions_and_implicit_writes(self):
        rules = self.config.creation
        rules['size'] = setting.CreationField(field='appearance.height_cm', label='身高', type='Height', mode='required')
        rules['voice'] = setting.CreationField(field='personality.traits', label='性格', type='List', mode='generated')
        rules['preference'] = setting.CreationField(field='intimacy.preferences.initiative', label='倾向', type='Text')
        rules['stage'] = setting.CreationField(field='state.extensions.stage', label='阶段', type='Integer',
                                               mode='derived', source='age', default=1)
        with patch.object(setting, 'player_template', wraps=setting.player_template) as template:
            form = creation.questionnaire(self.config, self.origin, self.card.id)
        template.assert_called_once_with(self.config, self.card.id, catalog=setting.content(self.config))
        self.assertIn(self.card.id, form['templates'])
        self.assertEqual({q['id'] for q in form['questions']}, set(form['types']))
        self.assertFalse({'age', 'size', 'skills', 'gear', 'preference'} & form['types'].keys())
        self.assertEqual(set(form['generated']), {'travel_note'})
        card, edits = self.build()
        self.assertEqual(card.model_dump(exclude_unset=True), MINIMAL)
        self.assertEqual(edits, {'extensions': {}})  # No fixed cash or derived stage.
        for answers in ({'age': 10}, {'size': '120'}, {'skills': []}, {'gear': ['包']}, {'preference': 'x'},
                        {'_generated': {'voice': ['冷静']}}):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                self.build(**answers)

    def test_generic_fields_without_native_state(self):
        card, edits = self.build(name='余音', other='音量微弱', talent='共鸣',
                                 _extensions={'quiet': {'type': 'core.Boolean', 'label': '轻声', 'value': True}})
        self.assertEqual(card.model_dump(exclude_unset=True),
                         {**MINIMAL, 'identity': {'name': '余音'}, 'supplement': '音量微弱'})
        self.assertEqual(self.card.model_dump(exclude_unset=True), MINIMAL)
        person = {'profile': card.model_dump(exclude_unset=True), 'extensions': {}}
        creation.apply({'story_id': 'herbalist', 'characters': {'traveler': person}}, edits)
        self.assertEqual(set(person), {'profile', 'extensions'})
        self.assertEqual(set(person['extensions']), {'talent', 'quiet'})

    def test_fields_enabled_independently_and_created_on_demand(self):
        self.config.archetypes['story.Carrier'] = setting.Archetype(
            capabilities=['biology.Body', 'inventory.Carrier', 'social.Intimacy'])
        self.config.cast_archetypes['traveler'] = 'story.Carrier'
        self.config.creation['size'] = setting.CreationField(field='appearance.height_cm', label='身高', type='Height')
        self.config.creation['style'] = setting.CreationField(field='intimacy.preferences.communication',
                                                              label='沟通', type='Text')
        form = creation.questionnaire(self.config, self.origin, self.card.id)
        self.assertTrue({'age', 'gear', 'size', 'style'} <= form['types'].keys())
        self.assertNotIn('skills', form['types'])
        card, edits = self.build(size='152', style='简短', gear=['地图'])
        self.assertEqual(card.model_dump(exclude_unset=True), {**MINIMAL, 'appearance': {'height_cm': '152'},
                         'intimacy': {'preferences': {'communication': '简短'}}})
        self.assertEqual(edits, {'extensions': {}, 'equipment': ['地图']})

    def test_world_default_and_card_override(self):
        config = setting.story('old-town').model_copy(deep=True)
        config.content.append('signals')
        form = creation.questionnaire(config, '初遇', self.card.id)
        self.assertTrue({'height', 'age', 'cash', 'major', 'russian'} <= form['types'].keys())
        self.profile['archetype'] = 'core.Entity'
        form = creation.questionnaire(config, '初遇', self.card.id)
        self.assertEqual(set(form['types']), {'name', 'other'})
        with self.assertRaises(ValueError):
            creation.build(config, '初遇', self.card.id, {'cash': 0}, None)
        card, edits = creation.build(config, '春节', self.card.id, {}, None)
        self.assertEqual(card.model_dump(exclude_unset=True), {**MINIMAL, 'archetype': 'core.Entity'})
        self.assertEqual(edits, {'extensions': {}})

    def test_apply_checks_actual_keys_before_writing(self):
        person = {'extensions': {}}
        state = {'story_id': 'herbalist', 'characters': {'traveler': person}, 'items': {}}
        for edits in ({'cash': 5}, {'skills': ['定位']}, {'equipment': ['地图']}, {'body': {}}):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                creation.apply(state, edits)
        self.assertEqual(person, {'extensions': {}})
        self.assertFalse(state['items'])
        person.update(cash=0, skills=[], inventory=[])
        creation.apply(state, {'cash': 5, 'skills': ['定位'], 'equipment': ['地图']})
        self.assertEqual(person['cash'], 5)
        self.assertEqual(person['skills'], ['定位'])
        self.assertEqual(state['items'][person['inventory'][0]], {'name': '地图'})
