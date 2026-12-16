"""Closed author resources, native action queue and history. No player saves."""
from copy import deepcopy
import unittest

import casting
import clothing
import modeling_context
from native_story import Story
import scenes
import setting
import state
from test_package_fixtures import manifest, manifest_for, resource


def manifests(initial):
    archetype = {'capabilities': ['equipment.Wearable', 'inventory.Carrier', 'anatomy.Hands',
                                  'spatial.Located', 'perception.Local']}
    start = dict(scene='hall', characters={'guest': initial}, items={
        'slipper_' + side: {'name': '拖鞋', 'clothing': {'type': 'wardrobe.HouseSlippers', 'side': side},
                            'location': {'scene': 'hall', 'relation': 'at'}} for side in ('left', 'right')})
    demo = manifest('fitting',
                    resource('fitting.Map', 'narrative.Map', {'scenes': {'hall': {'name': '门厅'}}}),
                    resource('fitting.World', 'narrative.World', dict(name='试衣', slug='fitting',
                             layout='fitting.Map', lore={}, modeling={'preset': 'minimal'})),
                    resource('fitting.A', 'narrative.Character', {'identity': {'name': '甲'}}),
                    resource('fitting.B', 'narrative.Character', {'identity': {'name': '乙'}}),
                    resource('fitting.Story', 'narrative.Story', dict(name='换衣', slug='fitting', world='fitting.World',
                             initial_control='guest', cast={'guest': 'fitting.A', 'other': 'fitting.B'},
                             archetypes={'story.Human': archetype}, default_archetype='story.Human',
                             default_start='home', starts={'home': start})), builtins=('narrative',))
    return {'narrative': manifest_for('narrative'), 'fitting': demo}


def action(action_id, kind, who='guest', **params):
    return dict(id=action_id, type='clothing.' + kind, roles={'actor': 'character:' + who}, params=params)


def turn(*actions, **edits):
    return dict(input='换衣', narration='换好了。', minutes=1, actions=list(actions), **edits)


class ProgressiveClothing(unittest.TestCase):
    def opening(self, **values):
        with setting.use_manifests(manifests(values)):
            return state.initial(story_id='fitting', seed=1)

    def test_shortcuts_and_preview(self):
        specs = [dict(type='wardrobe.ButtonShirt', key='shirt', color='白色', fit='oversized',
                      size='XL', garment_mm={'chest_inner': 1180})]
        direct = self.opening(clothing=specs)
        attire = direct['characters']['guest']['attire']
        self.assertEqual(direct['characters'], self.opening(attire=attire)['characters'])
        self.assertEqual(scenes.view(direct, 'other')['outerwear'], {'guest': '白色宽大衬衫'})
        self.assertNotIn('attire', direct['characters']['other'])
        self.assertNotIn('modeling', direct['characters']['guest'])
        with setting.use_manifests(manifests({'clothing': specs, 'modeling': {'domains': {'clothing': 'detailed'}}})):
            report = casting.preview('fitting', seed=1)['modeling']
            self.assertEqual(report['preset'], 'minimal')
            self.assertEqual(report['overrides']['character:guest'], {'clothing': 'detailed'})
            self.assertIn('equipment', report['modules'])

    def test_refine_transfer_and_rewear(self):
        first = self.opening(clothing='宽大白衬衫、灰袜')
        after = state.advance(first, turn(action('roll', 'Refine', source='宽大白衬衫', key='shirt',
                                                 slot='top', sleeves=True, rolled=['left'])))
        self.assertEqual(clothing.summary(after, 'guest'), '宽大白衬衫（左袖卷起） · 灰袜')
        self.assertEqual(after['items'], first['items'])
        later = state.advance(after, turn(action('lower', 'Adjust', key='shirt', side='left', rolled=False)))
        self.assertNotIn('卷起', clothing.summary(later, 'guest'))
        give = dict(id='give', type='inventory.Give', roles=dict(actor='character:guest',
                    item='item:white', recipient='character:other'))
        wear = dict(id='wear', type='clothing.Wear', roles=dict(actor='character:other', item='item:white'),
                    params={'key': 'my_shirt'})
        final = state.advance(later, turn(action('remove', 'TakeOff', key='shirt', item='white'), give, wear))
        self.assertEqual(clothing.summary(final, 'guest'), '灰袜')
        self.assertEqual(clothing.summary(final, 'other'), '宽大白衬衫')
        self.assertEqual(scenes.owners(final)['white'], 'other')
        self.assertEqual(final['generations']['item:white'], 1)
        self.assertEqual(final, state.normalize(final))
        with self.assertRaises(ValueError):
            state.advance(final, turn(dict(id='drop', type='inventory.Drop', roles=wear['roles'])))
        with self.assertRaises(ValueError):
            state.advance(final, turn(changes={'characters': {'other': {'inventory': []}}}))

    def test_failed_edits_and_bad_inputs(self):
        for value in (' ', [], [dict(type='wardrobe.Absent')], [dict(type='wardrobe.ButtonShirt', price=3)]):
            with self.assertRaises(ValueError):
                self.opening(clothing=value)
        first = self.opening(clothing='白衬衫')
        original = deepcopy(first)
        refine = action('first', 'Refine', source='白衬衫', key='shirt', slot='top', sleeves=True)
        for draft in (turn(refine, action('second', 'TakeOff', key='shirt', item='slipper_left')),
                      turn(action('unseen', 'Refine', source='大衣', key='coat', slot='coat')),
                      turn(changes={'characters': {'guest': {'attire': {}}}}),
                      turn(changes={'items': {'slipper_left': {'garment': {}}}})):
            with self.assertRaises(ValueError):
                state.advance(first, draft)
            self.assertEqual(first, original)

    def test_native_preview_commit_and_undo(self):
        root = self.opening(clothing=[dict(type='wardrobe.AnkleBoots')])
        db = Story()
        self.addCleanup(db.close)
        db.start_facts(root)
        db.fork('other', 0)
        expected = db.info()['branches']['main']
        draft = turn(dict(id='change', type='clothing.ChangeFootwear', roles={'actor': 'character:guest',
                     'left': 'item:slipper_left', 'right': 'item:slipper_right'},
                     params={'previous': 'at_feet', 'previous_ids': {'left': 'a', 'right': 'b'}}))
        options = dict(branch='main', expected=expected, request_id='shoes')
        preview = db.play(draft, preview=True, **options)
        self.assertEqual(db.info()['branches']['main'], expected)
        committed = db.play(draft, **options)
        self.assertEqual(preview['result']['outcomes'], committed['result']['outcomes'])
        self.assertTrue(db.play(draft, **options)['replayed'])
        current = db.info()['branches']['main']
        final = db.read(current['head'])
        self.assertEqual(scenes.item_rooms(final)['b'], 'hall')
        self.assertEqual(clothing.summary(final, 'guest'), '居家拖鞋')
        self.assertEqual(db.read(db.info()['branches']['other']['head']), root)
        db.undo('main', current)
        self.assertEqual(db.read(db.info()['branches']['main']['head']), root)

    def test_change_with_partial_description(self):
        root = self.opening(clothing='白衬衫、短靴')
        refine = action('confirm', 'Refine', key='shoes', slot='shoes', source='短靴', remaining_slot='top')
        change = dict(id='change', type='clothing.ChangeFootwear', roles={'actor': 'character:guest',
                      'left': 'item:slipper_left', 'right': 'item:slipper_right'},
                      params={'previous_ids': {'left': 'old_l', 'right': 'old_r'}})
        result = state.advance(root, turn(refine, change))
        self.assertIn('白衬衫', scenes.view(result, 'other')['outerwear']['guest'])
        change['params'] = {'empty_confirmed': True}
        with self.assertRaises(ValueError):
            state.advance(result, turn(change))
        bare = self.opening(clothing='白衬衫')
        self.assertIn('居家拖鞋', clothing.summary(state.advance(bare, turn(change)), 'guest'))

    def test_interval_evidence_does_not_become_an_exact_size(self):
        root = self.opening(attire={'foot_mm': {'left': {'low': 230, 'high': 242}}})
        shoe = root['items']['slipper_left']['garment']
        change = dict(id='change', type='clothing.ChangeFootwear', roles={'actor': 'character:guest',
                      'left': 'item:slipper_left'})
        for maximum, result in [(242, 'within_known_limits'), (230, 'uncertain'), (229, 'too_small')]:
            shoe['max_mm'] = maximum
            measure = root['characters']['guest']['attire']['foot_mm']['left']
            verdict = modeling_context.fit(measure, shoe, 'detailed')
            self.assertEqual(verdict, {'evidence': 'range', 'result': result})
            if result == 'too_small':
                with self.assertRaisesRegex(ValueError, '硬限'):
                    state.advance(root, turn(change))
            else:
                after = state.advance(root, turn(change))
                self.assertEqual(after['characters']['guest']['attire']['foot_mm']['left'], measure)
        with self.assertRaises(ValueError):
            self.opening(attire={'foot_mm': {'left': {'low': 240, 'high': 230}}})
