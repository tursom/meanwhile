"""Opening rosters, including the boundary between a template and a native actor."""

from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import casting
from native_db import temporary
import resource_runtime
import scenes
import setting
import state
import timeline
import visits


def turn(minutes=1, **extra):
    return dict(input='等一下', narration='钟又走了一格。', minutes=minutes, **extra)


class CastingTests(unittest.TestCase):
    def test_legacy_and_options(self):
        for key in setting.story_ids():
            with self.subTest(key=key):
                default = state.initial(story_id=key, seed=0)
                self.assertEqual(default, state.initial(story_id=key, casting={}, seed=0))
                self.assertEqual(casting.options(key)['slots'].keys(), default['characters'].keys())
        options = casting.options('daycare')
        self.assertFalse(options['slots']['doudou']['required'])
        self.assertTrue(options['slots']['teacher']['required'])
        self.assertIn('shared.anna', options['cards'])
        self.assertNotIn('shared.anna', setting.card_ids(setting.content(setting.story('daycare'))))
        with self.assertRaises(ValueError):
            state.initial(story_id='daycare', template='shared.anna', casting={'add': {'a': {'card': 'shared.anna'}}})

    def test_replace_add_remove_freeze(self):
        plan = {'replace': {'teacher': {'card': 'shared.anna'}, 'mai': {'card': 'residents.ali'}},
                'remove': ['doudou'], 'add': {'art': {'card': 'residents.baizhi', 'scene': 'study',
                    'adaptation': 'custom', 'supplement': '星期五来代课。', 'occupation': '美术老师', 'relation': '老师'}},
                'relationships': {'teacher->art': '同事'}}
        untouched = deepcopy(setting.library())
        for origin in setting.story('daycare').starts:
            s = state.initial(origin, 'daycare', casting=plan, answers={'name': '阿江'})
            self.assertEqual(s['characters']['child']['profile']['identity']['name'], '阿江')
            self.assertEqual(s['controlled_id'], 'child')
            self.assertEqual(setting.pinned_story(s).cast.keys(), s['characters'].keys())
            self.assertNotIn('doudou', s['characters'])
            self.assertFalse(any('doudou' in pair for pair in s['relationships']))
            self.assertEqual(s['relationships']['child->art']['identity'], '老师')
            self.assertEqual(s['relationships']['teacher->art']['identity'], '同事')
            self.assertEqual(scenes.where(s, 'art'), 'study')
            self.assertEqual(s['characters']['art']['profile']['supplement'], '星期五来代课。')
            teacher = s['characters']['teacher']['profile']
            self.assertEqual(teacher['identity']['occupation'], '托管老师')
            self.assertEqual(teacher['languages']['zh'], 'native')
            self.assertNotIn('intimacy', teacher)
            self.assertIn('安娜', s['memory']['recent'])
            self.assertNotIn('方老师', str(s['resources']['catalog']['lore']))
            self.assertIn('阿梨', str(s['resources']['catalog']['lore']))
            self.assertEqual(set(s['resources']['catalog']['packages']), {'daycare', 'narrative'})
            self.assertEqual(len(s['characters']['mai']['profile']['by_origin']), 1)
            with patch.object(setting, 'library', side_effect=AssertionError('live lookup')):
                after = state.advance(s, turn())
                self.assertEqual(teacher, after['characters']['teacher']['profile'])
        self.assertEqual(untouched, setting.library())
        self.assertIn('doudou', state.initial(story_id='daycare')['characters'])

    def test_preview_seed_and_cross_world_roster(self):
        plan = {'add': {'friend': {'pool': ['residents.baizhi', 'residents.sutao'], 'relation': '儿时玩伴'}}}
        p = casting.preview('daycare', casting=plan)
        for story in ('daycare', 'herbalist'):
            snap = state.initial(story_id=story, casting=plan, seed=p['seed'], control='friend')
            self.assertEqual(snap['controlled_id'], 'friend')
            self.assertEqual(snap['characters']['friend']['profile']['id'], p['cast']['friend']['card'])
            self.assertEqual(scenes.where(snap, 'friend'), setting.story(story).starts[snap['origin']].scene)
            self.assertEqual(snap['relationships'][setting.story(story).initial_control + '->friend']['identity'], '儿时玩伴')

    def test_invalid_plans(self):
        card = {'card': 'shared.anna'}
        for plan in ({'remove': ['child']}, {'add': {'teacher': card}}, {'remove': ['mother']},
                     {'add': {'external': card}}, {'remove': ['doudou', 'doudou']}, {'remove': ['missing']},
                     {'replace': {'teacher': {'pool': ['shared.anna', 'residents.ali']}}},
                     {'replace': {'teacher': {'card': 'shared.tursom'}}}, {'replace': {'mai': card}},
                     {'relationships': {'child->ghost': '旧识'}}, {'relationships': {'child->child': '自己'}},
                     {'add': {'friend': {**card, 'scene': 'ghost'}}}, {'add': {'bad': {'card': 'life.Drink'}}},
                     {'add': {'bad': {**card, 'arrival': 'trigger'}}}, {'replace': {'teacher': {**card, 'arrival': 'natural'}}},
                     {'add': {'a': {**card, 'profile': {}}}}, {'add': {'a': {'pool': ['shared.anna'] * 2}}}):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                casting.preview('daycare', casting=plan)

    def test_arrival_branch_and_local_preview(self):
        plan = {'add': {'a': {'card': 'residents.ali', 'arrival': 'delayed', 'after': 10, 'relation': '邻居'},
                        'b': {'card': 'residents.tiaotiao', 'arrival': 'trigger', 'trigger': '老师点名', 'scene': 'club'},
                        'c': {'card': 'residents.shenyan', 'arrival': 'natural'}},
                'relationships': {'b->a': '同学'}}
        controlled = state.initial(story_id='daycare', casting=plan, control='a')
        self.assertIn('a', controlled['characters'])
        self.assertNotIn('a', controlled['resources']['waiting'])
        s = state.initial(story_id='daycare', casting=plan)
        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, s)
        self.assertNotIn('a', scenes.view(s, 'child')['people'])
        self.assertNotIn('child->a', s['relationships'])
        self.assertEqual(resource_runtime.summary(s['resources'], s['characters'])['waiting']['b']['trigger'], '老师点名')
        for request in (['a'], ['b', 'b'], ['unknown']):
            with self.assertRaises(ValueError):
                state.advance(s, turn(arrivals=request))
        anticipated = timeline.reader(db, 0).preview(turn(10))
        self.assertIn('a', anticipated['characters'])
        self.assertNotIn('a', timeline.load(db, 0)['characters'])
        first = timeline.play(db, turn(9, arrivals=['b']))
        before = timeline.load(db, first)
        self.assertEqual(scenes.where(before, 'b'), 'club')
        self.assertNotIn('b->a', before['relationships'])
        second = timeline.play(db, turn(1, arrivals=['c']))
        after = timeline.load(db, second)
        self.assertEqual(after['relationships']['b->a']['identity'], '同学')
        self.assertEqual(after['relationships']['child->a']['identity'], '邻居')
        self.assertEqual(after['resources']['waiting'], {})
        with self.assertRaises(ValueError):
            state.advance(after, turn(arrivals=['b']))
        timeline.play(db, turn())
        timeline.mark(db, '另一线', 0, branch=True)
        other = timeline.play(db, turn(1), branch='另一线')
        self.assertNotIn('b', timeline.load(db, other)['characters'])
        self.assertIn('b', timeline.load(db, second)['characters'])

    def test_added_native_can_visit(self):
        source = state.initial(story_id='daycare', casting={'add': {'a': {'card': 'residents.ali'}}})
        target = state.initial(story_id='herbalist')
        args = SimpleNamespace(source='来源', who='a', alias='guest', mode='guest',
                               item=[], memories=False, relationship=False)
        result = visits.arrive(target, source, 0, args)
        self.assertEqual(result['visitors']['guest']['source_instance'], 'a')
        self.assertNotIn('guest', visits.depart(state.advance(result, turn()), 'guest')['characters'])

    def test_play_every_slot_and_global_card(self):
        for slug in setting.story_ids():
            for who in setting.story(slug).cast:
                with self.subTest(slug=slug, who=who):
                    s = state.initial(story_id=slug, casting={'control': who})
                    self.assertEqual(state.advance(s, turn())['controlled_id'], who)
        for key in casting.options('daycare')['cards']:
            with self.subTest(key=key):
                plan = {'replace': {'child': {'card': key}}}
                s = state.initial(story_id='daycare', casting=plan)
                ident = s['characters']['child']['profile']['identity']
                self.assertEqual(ident['name'], setting.load_card(key).identity.name)
                self.assertEqual(ident.get('age_years'), setting.load_card(key).identity.age_years)
        chosen = {'replace': {'child': {'card': 'residents.ali'}}}
        s = state.initial(story_id='daycare', casting=chosen, answers={'name': '小花'})
        self.assertEqual(s['characters']['child']['profile']['identity']['name'], '小花')
        with self.assertRaises(ValueError):
            state.initial(story_id='daycare', casting=chosen, template='daycare.Child')

    def test_initial_data_and_private_inspection(self):
        plan = {'control': 'teacher', 'initial': {
            'world': {'weather': '阴', 'clock': '16:03'}, 'memory': {'accounts': '已缴费'},
            'characters': {'teacher': {'profile': {'identity': {'name': '沈老师'}, 'appearance': {'height_cm': '161'}},
                                        'spatial': {'scene': 'yard'}, 'body': {'stamina': {'current': 88}}}},
            'scenes': {'yard': {'name': '院子'}, 'club': {'facilities': {'shelf': {'$delete': True}}}},
            'passages': {'to_yard': {'a': 'club', 'b': 'yard', 'door': 'open'}},
            'items': {'ball': {'name': '皮球', 'location': {'scene': 'yard', 'relation': 'at'}}},
            'relationships': {'mai->child': {'identity': '同学', 'trust': 90}},
            'graph': {'node_types': {'graph.Note': {}}, 'nodes': {'tip': {'type': 'graph.Note'}}}}}
        raw = deepcopy(plan)
        self.assertNotIn('initial', casting.preview('daycare', casting=plan))
        preview = casting.preview('daycare', casting=plan, inspect=True)
        self.assertNotIn('location', preview['initial']['world'])
        self.assertNotIn('capabilities', preview['initial']['characters']['teacher'])
        self.assertNotIn('id', preview['initial']['characters']['teacher']['profile'])
        s = state.initial(story_id='daycare', casting=plan, seed=preview['seed'])
        self.assertEqual(s['world']['location'], '院子')
        self.assertEqual(s['characters']['teacher']['body']['height'], '161')
        self.assertEqual(s['characters']['teacher']['body']['stamina']['current'], 88)
        self.assertEqual(s['relationships']['mai->child']['trust'], 90)
        self.assertNotIn('shelf', s['scenes']['club']['facilities'])
        self.assertIn('沈老师', s['memory']['recent'])
        self.assertEqual(s['memory']['accounts'], '已缴费')
        self.assertIn('ball', scenes.view(s, 'teacher')['items'])
        self.assertIn('tip', state.advance(s, turn())['graph']['nodes'])
        self.assertEqual(plan, raw)
        self.assertIn('shelf', state.initial(story_id='daycare')['scenes']['club']['facilities'])

    def test_extra_packages_are_linked_and_pinned(self):
        plan = {'packages': ['magic_ui', 'demo', 'life', 'fantasy'], 'initial': {
            'components': {'character:child': {'magic.Caster': {'mana': {'current': 55, 'capacity': 100}}}}}}
        p = casting.preview('daycare', casting=plan)
        self.assertIn('magic', p['packages'])
        s = state.initial(story_id='daycare', casting=plan)
        self.assertEqual(s['world_id'], 'guihua-lane')
        self.assertNotIn('keeper', s['characters'])
        self.assertEqual(s['components']['character:child']['magic.Caster']['mana']['current'], 55)
        self.assertIn('life.Daily', s['resources']['bindings']['child'])
        self.assertEqual(s['rulesets'][0]['id'], 'demo.rest')
        with patch.object(setting, 'library', side_effect=AssertionError('live lookup')):
            self.assertEqual(state.advance(s, turn(60))['characters']['child']['body']['satiety'], 60)
        self.assertNotIn('magic', state.initial(story_id='daycare')['definitions']['modules'])
        for packages in (['missing_package'], ['../magic'], ['magic', 'magic']):
            with self.assertRaises(ValueError):
                casting.preview('daycare', casting={'packages': packages})

    def test_bad_initial_data(self):
        for value in ({'step': 3}, {'author': {}}, {'resources': {}}, {'world': {'location': '这里'}},
                      {'characters': {'missing': {}}}, {'characters': {'child': {'capabilities': []}}},
                      {'characters': {'child': {'profile': {'id': 'x'}}}},
                      {'characters': {'child': {'spatial': {'scene': 'missing'}}}},
                      {'characters': {'child': {'profile': {'by_origin': {'other:x': ['别人的历史']}}}}},
                      {'characters': {'child': {'body': {'health': 101}}}}, {'memory': {'next': None}},
                      {'scenes': {'entry': {'$delete': True}}}, {'items': {'unknown': {'$delete': True}}}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                casting.preview('daycare', casting={'initial': value})
