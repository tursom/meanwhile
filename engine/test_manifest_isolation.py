"""Opening combinations are request-local; timelines own their frozen resources."""

import asyncio
from copy import deepcopy
import sqlite3
import unittest
from unittest.mock import patch

import casting
import creation
import resource_catalog
import setting
import state
from test_solo import manifest_for
from test_visits import invite
import timeline


def combination(version):
    manifests = {name: manifest_for(name) for name in ('harbor', 'narrative', 'life', 'investigation')}
    harbor = manifests['harbor']
    harbor['version'] = version
    data = {r['id']: r['data'] for r in harbor['resources']}
    data['harbor.Story']['name'] = '故事' + version
    data['harbor.Story']['creation']['name']['label'] = '姓名' + version
    data['harbor.World']['name'] = '世界' + version
    data['harbor.Map']['scenes']['studio']['name'] = '影室' + version
    data['harbor.Photographer']['identity']['name'] = '搭档' + version
    manifests['guests'] = {'id': 'guests', 'version': version, 'requires': {'narrative': '1.0.0'}, 'resources': [
        {'id': 'guests.Actor', 'type': 'narrative.Character', 'data': {
            'identity': {'name': '来客' + version}, 'archetype': 'investigation.Investigator'}},
    ]}
    manifests['bonus'] = {'id': 'bonus', 'version': version, 'resources': [
        {'id': 'bonus.Extra', 'type': 'core.System', 'data': {}},
    ]}
    return manifests


class ManifestIsolation(unittest.TestCase):
    def setUp(self):
        self.a = combination('1.1.0')
        self.b = combination('2.0.0')

    def opening(self, version):
        self.assertEqual(setting.story_ids(), ['harbor'])
        config = setting.story('harbor')
        self.assertEqual(config.name, '故事' + version)
        self.assertEqual(setting.world(config.world).name, '世界' + version)
        form = creation.questionnaire(config, config.default_start)
        self.assertEqual(form['questions'][0]['question'], '姓名' + version)
        self.assertNotIn('guests.Actor', form['templates'])
        options = casting.options('harbor')
        self.assertEqual(options['scenes']['studio'], '影室' + version)
        self.assertEqual(options['cards']['guests.Actor']['name'], '来客' + version)
        self.assertNotIn('shared.anna', options['cards'])
        self.assertFalse(options['packages']['bonus']['included'])
        plan = {'packages': ['bonus'], 'add': {'guest': {'card': 'guests.Actor', 'arrival': 'delayed', 'after': 1}}}
        preview = casting.preview('harbor', casting=plan, seed=3, inspect=True)
        self.assertEqual(preview['cast']['partner']['name'], '搭档' + version)
        self.assertEqual(preview['cast']['guest']['name'], '来客' + version)
        self.assertEqual(preview['packages']['bonus'], version)
        self.assertNotIn('guests', preview['packages'])
        return dict(story_id='harbor', casting=plan, seed=preview['seed'])

    def save(self, args):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, state.initial(**args))
        self.assertNotIn('casting', setting.library())
        return db

    def test_interleaved_openings_and_offline_play(self):
        local = setting.library(), setting.story('harbor'), setting.world('harbor')
        caches = (setting.library, setting.story, setting.world)
        before = [fn.cache_info() for fn in caches]
        with patch.object(resource_catalog, 'load', side_effect=AssertionError('workspace lookup')):
            with setting.use_manifests(self.a):
                args_a = self.opening('1.1.0')
                self.a.clear()  # The manager must own its inputs through the entire opening.
                with setting.use_manifests(self.b):
                    args_b = self.opening('2.0.0')
                    db_b = self.save(args_b)
                db_a = self.save(args_a)
            self.b.clear()
        self.assertEqual(before, [fn.cache_info() for fn in caches])
        for old, current in zip(local, (setting.library(), setting.story('harbor'), setting.world('harbor'))):
            self.assertIs(old, current)

        with (patch.object(setting, 'story', side_effect=AssertionError('live story')),
              patch.object(setting, 'world', side_effect=AssertionError('live world')),
              patch.object(resource_catalog, 'load', side_effect=AssertionError('workspace lookup')),
              patch.object(resource_catalog, 'load_closed', side_effect=AssertionError('combination lookup'))):
            for db, version in ((db_a, '1.1.0'), (db_b, '2.0.0')):
                root = timeline.load(db, 0)
                self.assertEqual(setting.pinned_world(root).name, '世界' + version)
                self.assertEqual(setting.pinned_story(root).name, '故事' + version)
                self.assertNotIn('guest', root['characters'])
                node = timeline.play(db, {'input': '等', 'narration': '门开了。', 'minutes': 1})
                snap = timeline.load(db, node)
                self.assertEqual(snap['world']['location'], '影室' + version)
                self.assertEqual(snap['characters']['partner']['profile']['identity']['name'], '搭档' + version)
                self.assertEqual(snap['characters']['guest']['profile']['identity']['name'], '来客' + version)
                self.assertIn('bonus.Extra', snap['resources']['bindings']['guest'])
                self.assertNotIn('guests', snap['resources']['catalog']['packages'])

    def test_task_isolation_and_exception_cleanup(self):
        async def request(manifests):
            with setting.use_manifests(manifests):
                await asyncio.sleep(0)
                return setting.story('harbor').name

        async def run():
            return await asyncio.gather(request(self.a), request(self.b))

        with setting.use_manifests({'bonus': self.a['bonus']}):
            self.assertEqual(asyncio.run(run()), ['故事1.1.0', '故事2.0.0'])
            with self.assertRaisesRegex(RuntimeError, 'cancel'):
                with setting.use_manifests(self.a):
                    raise RuntimeError('cancel')
            self.assertEqual(setting.story_ids(), [])

    def test_no_fallback_for_dependencies_cards_packages_or_rules(self):
        del self.b['life']  # Available both in the outer combination and on disk.
        with setting.use_manifests(self.a):
            with self.assertRaisesRegex(ValueError, 'life'), setting.use_manifests(self.b):
                self.fail('missing dependency was accepted')
            self.assertEqual(setting.story('harbor').name, '故事1.1.0')
            with self.assertRaises(ValueError):
                setting.story('herbalist')
            with self.assertRaises(ValueError):
                setting.load_rulesets(['demo.rest'])
            with self.assertRaises(ValueError):
                state.initial(story_id='harbor', template='guests.Actor')
            for plan in ({'packages': ['magic']}, {'add': {'other': {'card': 'shared.anna'}}}):
                with self.subTest(plan=plan), self.assertRaises(ValueError):
                    casting.preview('harbor', casting=plan)
            self.assertEqual(set(state.initial(story_id='harbor')['resources']['catalog']['packages']),
                             {'harbor', 'narrative', 'life', 'investigation'})

    def test_reject_invalid_entries_before_yield(self):
        with setting.use_manifests(self.a):
            for name, edits in [('Story', {}), ('World', {}), ('Story', {'slug': '../bad'}),
                                ('World', {'slug': ''}), ('Story', {'initial_control': 'absent'}),
                                ('Story', {'starts': {'晨报': {'scene': 'absent'}}}),
                                ('World', {'overrides': {'bad': {}}}), ('Story', {'stdlib': ['unknown']})]:
                bad = deepcopy(self.b)
                resources = bad['harbor']['resources']
                entry = next(r for r in resources if r['id'] == 'harbor.' + name)
                if edits:
                    entry['data'].update(edits)
                else:
                    resources.append(dict(entry, id='harbor.Duplicate'))
                with self.subTest(name=name, edits=edits), self.assertRaises(ValueError), setting.use_manifests(bad):
                    self.fail('invalid combination was accepted')
                self.assertEqual(setting.world('harbor').name, '世界1.1.0')
            self.b['bonus']['resources'][0]['data'] = {'defaults': {'unknown': 1}}
            with self.assertRaises(ValueError), setting.use_manifests(self.b):
                self.fail('unused invalid system was accepted')

    def test_component_only_and_required_form(self):
        del self.a['harbor']
        with setting.use_manifests(self.a):
            self.assertEqual(setting.story_ids(), [])
            self.assertEqual(setting.load_card('guests.Actor').identity.name, '来客1.1.0')
        story = next(r['data'] for r in self.b['harbor']['resources'] if r['id'] == 'harbor.Story')
        story['creation']['name']['mode'] = 'required'
        with setting.use_manifests(self.b):
            config = setting.story('harbor')
            self.assertTrue(creation.questionnaire(config, config.default_start)['controls']['name']['required'])
            with self.assertRaisesRegex(ValueError, '必填'):
                state.initial(story_id='harbor')
            snap = state.initial(story_id='harbor', answers={'name': '林'})
            self.assertEqual(snap['characters']['reporter']['profile']['identity']['name'], '林')

    def test_default_cast_visitors_do_not_require_source_library(self):
        with setting.use_manifests(self.a):
            source = state.initial(story_id='harbor')
        with setting.use_manifests(self.b):
            target = state.initial(story_id='harbor')
        with setting.use_manifests({}):
            result = invite(target, source, 'partner')
            after = state.advance(result, {'input': '等', 'narration': '门开了。', 'minutes': 1})
            self.assertEqual(after['characters']['guest']['profile']['identity']['name'], '搭档1.1.0')
