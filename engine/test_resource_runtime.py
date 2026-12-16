"""Package behavior through the real Harbor story and temporary native timelines."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

import creation
import resource_catalog
import resource_runtime
import setting
import state
import story
from test_package_fixtures import manifest, resource
from native_db import temporary
import timeline


def turn(minutes, *actions, actor='reporter', **edits):
    draft = dict(input='调查', narration='窗外起雾了。', minutes=minutes, **edits)
    if actions:
        draft['invoke'] = [dict(actor=actor, action=key) for key in actions]
    return draft


def components(snapshot, actor='reporter'):
    return snapshot['components']['character:' + actor]


def needs(snapshot, actor='reporter'):
    body = snapshot['characters'][actor]['body']
    volume = components(snapshot, actor)['physiology.Bladder']['volume']
    return body['satiety'], body['hydration'], body['sleepiness'], volume['current']


def events(snapshot):
    return [(e['minute'], e['actor'], e['event']) for e in snapshot['resources']['events']]


def demo_catalog(*entries):
    resources = [resource('demo.' + key, 'core.' + kind, data) for key, kind, data in entries]
    demo = manifest('demo', *resources, builtins=('life',))
    return resource_catalog.load(['harbor', 'demo'], overrides={'demo': demo})


def demo_start(*entries):
    catalog = demo_catalog(*entries)
    resource_runtime.validate(catalog)
    with patch.object(setting, 'content', return_value=catalog):
        return state.initial(story_id='harbor', seed=0)


class HarborBehavior(unittest.TestCase):
    def test_start_resolves_inherited_cast_and_applies_defaults_only_to_missing_fields(self):
        root = state.initial(story_id='harbor', seed=0)
        self.assertEqual((root['step'], root['origin'], root['world']['clock']), (0, '晨报', '08:00'))
        self.assertEqual(root['controlled_id'], 'reporter')
        runtime = root['resources']
        self.assertEqual((runtime['seed'], runtime['serial'], runtime['events']), (0, 0, []))
        self.assertEqual(set(runtime['catalog']['packages']), {'harbor', 'life', 'investigation', 'narrative'})
        for actor, card, name in [('reporter', 'harbor.Reporter', '许砚'), ('partner', 'harbor.Photographer', '沈禾')]:
            person = root['characters'][actor]
            self.assertEqual(person['profile']['id'], card)
            self.assertEqual(person['profile']['identity']['name'], name)
            self.assertEqual(person['archetype'], 'investigation.Investigator')
            self.assertEqual(person['spatial']['scene'], 'studio')
            self.assertCountEqual(runtime['bindings'][actor], ['life.Daily', 'investigation.Checks'])
            self.assertEqual(components(root, actor)['investigation.Sheet'], {'sanity': 60, 'spot': 55})
        self.assertEqual(needs(root), (34, 75, 10, 60))
        self.assertEqual(needs(root, 'partner'), (65, 75, 10, 60))

    def test_creation_infers_percentage_and_targets_original_instance_not_controller(self):
        form = creation.questionnaire(setting.story('harbor'), '晨报')
        self.assertEqual(form['player'], 'harbor.Reporter')
        self.assertIn('harbor.Photographer', form['templates'])
        spot = form['controls']['spot']
        self.assertEqual((form['types']['spot'], spot['value_type'], spot['min'], spot['max']),
                         ('Integer', 'std.Percentage', 0, 100))
        for value in (0, 100):
            with self.subTest(value=value):
                root = state.initial(story_id='harbor', seed=0, control='partner', answers={'name': '林', 'spot': value})
                self.assertEqual(root['controlled_id'], 'partner')
                self.assertEqual(root['characters']['reporter']['profile']['identity']['name'], '林')
                self.assertEqual(components(root)['investigation.Sheet'], {'sanity': 60, 'spot': value})
                self.assertEqual(components(root, 'partner')['investigation.Sheet']['spot'], 55)
                check = state.advance(root, turn(0, 'investigation.Spot'))['resources']['events'][0]
                self.assertEqual(check['target'], value)
                self.assertEqual(check['event'], 'investigation.Found' if value else 'investigation.Missed')
        for value in (-1, 101, True, '55', 55.5):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, '侦查技能'):
                state.initial(story_id='harbor', answers={'spot': value})

    def test_hourly_ticks_use_elapsed_boundaries_and_preserve_event_order_across_splits(self):
        root = state.initial(story_id='harbor', seed=1)
        split = state.advance(root, turn(59))
        self.assertEqual(needs(split), needs(root))
        self.assertEqual(events(split), [])
        split = state.advance(split, turn(1))
        self.assertEqual(needs(split), (29, 69, 14, 90))
        self.assertEqual(events(split), [(60, 'reporter', 'life.Hungry')])
        history = events(split)
        for minutes in (0, 65, 294, 1, 120):
            split = state.advance(split, turn(minutes))
            history.extend(events(split))
        whole = state.advance(root, turn(540))
        self.assertEqual(history, events(whole))
        self.assertEqual(history, [
            (60, 'reporter', 'life.Hungry'),
            (420, 'partner', 'life.Thirsty'), (420, 'reporter', 'life.Thirsty'),
            (480, 'partner', 'life.Hungry'),
            (480, 'partner', 'life.NeedsBathroom'), (480, 'reporter', 'life.NeedsBathroom'),
        ])
        self.assertEqual(split['world'], whole['world'])
        self.assertEqual(split['components'], whole['components'])
        self.assertEqual(needs(split), (0, 21, 46, 330))
        self.assertEqual(needs(split, 'partner'), (20, 21, 46, 330))
        for actor in root['characters']:
            self.assertEqual(needs(split, actor), needs(whole, actor))

    def test_threshold_rearms_only_after_recovery(self):
        root = state.initial(story_id='harbor')
        # Partner starts at 65. Exactly 30 is not yet below the hunger threshold.
        at_limit = state.advance(root, turn(420))
        self.assertEqual(needs(at_limit, 'partner')[0], 30)
        self.assertNotIn((420, 'partner', 'life.Hungry'), events(at_limit))
        recovered = state.advance(at_limit, turn(60, 'life.Eat', actor='partner'))
        self.assertIn((480, 'partner', 'life.Hungry'), events(recovered))
        self.assertEqual(needs(recovered, 'partner')[0], 60)
        later = state.advance(recovered, turn(480))
        self.assertEqual(events(later), [(900, 'partner', 'life.Hungry')])

    def test_drink_drains_event_chain_before_next_call_and_keeps_capacity(self):
        root = state.initial(story_id='harbor')
        before = state.advance(root, turn(420))
        self.assertEqual(needs(before)[-1], 270)
        after = state.advance(before, turn(0, 'life.Drink', 'life.Relieve', 'life.Drink'))
        self.assertEqual(events(after), [(420, 'reporter', 'life.Drank'),
                                         (420, 'reporter', 'life.NeedsBathroom'),
                                         (420, 'reporter', 'life.Drank')])
        self.assertEqual(needs(after), (0, 83, 38, 40))
        self.assertEqual(needs(after, 'partner'), needs(before, 'partner'))
        self.assertEqual(components(after)['physiology.Bladder']['volume'], {'current': 40, 'capacity': 400})
        self.assertEqual(needs(state.advance(after, turn(0, 'life.Drink')))[1], 100)
        self.assertEqual(events(state.switch_control(after, 'partner')), [])

    def test_clock_ownership_and_same_turn_derived_flags(self):
        root = state.initial(story_id='harbor', seed=0)
        full = state.advance(root, turn(720))
        self.assertTrue(components(full)['physiology.Bladder']['overflowing'])
        emptied = state.advance(full, turn(0, 'life.Relieve'))
        self.assertFalse(components(emptied)['physiology.Bladder']['overflowing'])
        components(root)['physiology.Bladder']['urine_amount'] = 1
        self.assertEqual(needs(state.advance(root, turn(60)))[3], 120)

    def test_seeded_checks_replay_across_turns_and_apply_loss_before_next_roll(self):
        # Fixed replay vector: exact success at 79, then two failures with a changing target.
        root = state.initial(story_id='harbor', seed=0, answers={'spot': 79})
        calls = ('investigation.Spot', 'investigation.Sanity', 'investigation.Sanity')
        together = state.advance(root, turn(0, *calls))
        expected = [dict(actor='reporter', minute=0, sides=100, event=event, roll=roll, target=target)
                    for event, roll, target in [('investigation.Found', 79, 79),
                                                ('investigation.Shaken', 67, 60),
                                                ('investigation.Shaken', 84, 58)]]
        self.assertEqual(together['resources']['events'], expected)
        self.assertEqual(together['resources']['serial'], 3)
        self.assertEqual(components(together)['investigation.Sheet']['sanity'], 56)
        self.assertEqual(components(together, 'partner')['investigation.Sheet']['sanity'], 60)
        split = state.initial(story_id='harbor', seed=0, answers={'spot': 79})
        for action, event in zip(calls, expected):
            split = state.advance(split, turn(0, action))
            self.assertEqual(split['resources']['events'], [event])
        self.assertEqual(split['components'], together['components'])
        other = state.advance(state.initial(story_id='harbor', seed=1, answers={'spot': 79}), turn(0, *calls))
        self.assertEqual([e['roll'] for e in other['resources']['events']], [11, 59, 54])
        self.assertEqual(components(other)['investigation.Sheet']['sanity'], 60)


class ResourceIntegration(unittest.TestCase):
    def start(self, root):
        self.db = temporary()
        self.addCleanup(self.db.close)
        with self.db:
            timeline.schema(self.db)
            timeline.start(self.db, root)

    def execute(self, *args, **payload):
        command = story.command_parser().parse_args(args)
        vars(command).update(payload)
        lines = []
        with self.db:
            self.db.begin(write=command.command == 'commit')
            result = story.execute(self.db, Path('test.sqlite'), command,
                                   emit=lambda *parts: lines.append(' '.join(map(str, parts))))
        return result, '\n'.join(lines)

    def test_preview_and_versioned_commit_replay_identically_on_fork(self):
        root = state.initial(story_id='harbor', seed=0)
        self.start(root)
        draft = turn(60, 'life.Drink', 'investigation.Spot', 'investigation.Sanity')
        brief = json.loads(self.execute('graph', 'preview', '--brief', draft=draft)[1])
        full = json.loads(self.execute('graph', 'preview', draft=draft)[1])
        self.assertEqual(brief['resource_events'], full['resource_events'])
        self.assertEqual(brief['rule_effects'], full['rule_effects'])
        self.assertIn(dict(actor='reporter', field='body.hydration', before=69, after=94), brief['rule_effects'])
        self.assertIn(dict(actor='character:reporter', field='physiology.Bladder.volume', before=90, after=130),
                      brief['rule_effects'])
        self.assertEqual(timeline.active(self.db), ('main', 0, 0))
        self.assertEqual(timeline.load(self.db, 0), root)
        receipt, _ = self.execute('commit', brief['version'], turn=draft)
        saved = timeline.load(self.db, receipt['node'])
        self.assertEqual(saved['resources']['events'], brief['resource_events'])
        self.assertEqual(saved['resources']['serial'], 2)
        self.assertEqual(saved['turn']['invoke'], draft['invoke'])
        self.assertEqual(needs(saved), (29, 94, 14, 130))
        self.assertEqual(components(saved)['investigation.Sheet']['sanity'], 58)
        with self.assertRaises(story.VersionConflict):
            self.execute('commit', brief['version'], turn=draft)
        self.assertEqual(timeline.active(self.db), ('main', receipt['node'], 1))
        timeline.mark(self.db, 'replay', 0, branch=True)
        replay = timeline.load(self.db, timeline.play(self.db, draft))
        self.assertEqual(replay, saved)
        self.assertEqual(timeline.load(self.db, 0), root)

    def test_context_and_continued_play_use_frozen_lore_and_packages(self):
        lore = [dict(comment='港口', content='灯塔常明', constant=True, disable=False, key=[], order=1)]
        with patch.object(setting, 'lore', return_value=lore):
            root = state.initial(story_id='harbor', seed=0)
        lore[0]['content'] = '改写后的世界书'
        self.start(root)
        with (patch.object(resource_catalog, 'load', side_effect=AssertionError('read live packages')),
              patch.object(setting, 'lore', side_effect=AssertionError('read live lore'))):
            meta, text = self.execute('context', '信封')
            self.assertIn('【港口】灯塔常明', text)
            self.assertNotIn('第七张底片', text)
            delta, active = self.execute('context', '暗房 底片', '--since', meta['cursor'])
            self.assertEqual(delta['mode'], 'delta')
            self.assertEqual(active.count('【错位的底片】第七张底片'), 1)
            _, inactive = self.execute('context', '信封', '--since', delta['cursor'])
            self.assertIn('【港口】灯塔常明', inactive)
            self.assertNotIn('第七张底片', inactive)
            draft = turn(60, 'investigation.Spot')
            preview = json.loads(self.execute('graph', 'preview', '--brief', draft=draft)[1])
            self.assertEqual(preview['version'], meta['version'])
            receipt, _ = self.execute('commit', meta['version'], turn=draft)
            view = timeline.reader(self.db, receipt['node'])
            facts, _ = story.context_facts(view.window(context=True), view)
            summary = facts['state']['resources']
            self.assertEqual(summary['events'], preview['resource_events'])
            self.assertNotIn('catalog', summary)
            self.assertCountEqual(summary['actions']['reporter'], ['investigation.Spot', 'investigation.Sanity',
                                                                   'life.Drink', 'life.Eat', 'life.Relieve'])
            self.assertIn('【错位的底片】', self.execute('context', '暗房')[1])

    def test_nonhuman_story_does_not_install_life(self):
        root = state.initial(story_id='tide')
        self.assertNotIn('life', root['resources']['catalog']['packages'])
        self.start(root)
        with patch.object(resource_catalog, 'load', side_effect=AssertionError('read live packages')):
            self.assertNotIn('life.Drink', self.execute('context')[1])
            with self.assertRaisesRegex(ValueError, '未装配动作'):
                timeline.play(self.db, turn(0, 'life.Drink', actor='city'))
            result = timeline.load(self.db, timeline.play(self.db, turn(60)))
            self.assertEqual(result['step'], 1)
            self.assertNotIn('body', result['characters']['city'])

    def test_invalid_calls_and_double_writes_do_not_advance_or_consume_rolls(self):
        root = state.initial(story_id='harbor', seed=0)
        self.start(root)
        cases = [
            ('未装配动作', turn(60, 'investigation.Spot', 'life.Unknown')),
            ('未装配动作', turn(0, 'life.Drink', actor='ghost')),
            ('缺少组件属性', turn(0, components={'character:reporter': {'investigation.Sheet': None}})),
            ('不满足动作条件', turn(0, 'life.Relieve', 'life.Relieve')),
            ('不能重复结算', turn(60, changes={'characters': {'reporter': {'body': {'satiety': 29}}}})),
            ('不能重复结算', turn(0, 'life.Drink', components={
                'character:reporter': {'physiology.Bladder': {'volume': {'increase': 40}}}})),
        ]
        for message, draft in cases:
            with self.subTest(draft=draft):
                with self.assertRaisesRegex(ValueError, message), self.db:
                    timeline.play(self.db, draft)
                self.assertEqual(timeline.active(self.db), ('main', 0, 0))
                self.assertEqual(timeline.load(self.db, 0), root)
        saved = timeline.load(self.db, timeline.play(self.db, turn(0, 'investigation.Spot')))
        self.assertEqual(saved['resources']['events'][0]['roll'], 79)

    def test_ruleset_and_hourly_rule_cannot_both_write_satiety(self):
        rule = {'id': 'snack', 'on': 'time_elapsed', 'select': 'core.Character',
                'effects': [dict(field='body.satiety', op='adjust', value=1, when=True)]}
        pack = dict(id='demo.snacks', ir='story.rules/2', version='1.0.0', requires={}, rules=[rule])
        root = demo_start(('Snacks', 'RuleSet', pack))
        self.start(root)
        # The ruleset alone is valid. At minute 60 life.Hourly also writes the same field.
        receipt, _ = self.execute('context')
        draft = turn(60)
        with self.assertRaisesRegex(ValueError, r'body\.satiety 不能重复结算'):
            self.execute('graph', 'preview', '--brief', draft=draft)
        with self.assertRaisesRegex(ValueError, r'body\.satiety 不能重复结算'):
            self.execute('commit', receipt['version'], turn=draft)
        self.assertEqual(timeline.active(self.db), ('main', 0, 0))
        valid, _ = self.execute('commit', receipt['version'], turn=turn(59))
        self.assertEqual(needs(timeline.load(self.db, valid['node']))[0], 35)

    def test_created_and_recursive_event_limit(self):
        root = demo_start(
            ('Start', 'Rule', dict(system='life.Daily', event='core.Created', effects=[{'emit': 'demo.Ready'}])),
            ('Run', 'Action', dict(system='life.Daily', effects=[{'emit': 'demo.Ping'}])),
            ('Loop', 'Rule', dict(system='life.Daily', event='demo.Ping', effects=[{'emit': 'demo.Ping'}])),
        )
        self.assertEqual(events(root), [(0, 'partner', 'demo.Ready'), (0, 'reporter', 'demo.Ready')])
        self.start(root)
        with self.assertRaisesRegex(ValueError, '资源事件数量超限'), self.db:
            timeline.play(self.db, turn(0, 'life.Drink', 'demo.Run'))
        self.assertEqual(timeline.active(self.db), ('main', 0, 0))
        after = timeline.load(self.db, timeline.play(self.db, turn(0)))
        self.assertEqual(events(after), [])
        self.assertEqual(needs(after), needs(root))

    def test_linker_rejects_undeclared_dependencies_fields_and_forged_events(self):
        action = dict(system='life.Daily', effects=[{'emit': 'demo.Done'}])
        for message, override in [
            ('未声明依赖', dict(system='investigation.Checks')),
            ('未声明字段', dict(effects=[dict(field='food', op='set', value='missing')])),
            ('不能伪造外部事件', dict(effects=[{'emit': 'life.Drank'}])),
            ('跨阈值条件', dict(when=[dict(field='food', op='crosses_below', value=30)])),
        ]:
            catalog = demo_catalog(('Bad', 'Action', action | override))
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, message):
                resource_runtime.validate(catalog)
