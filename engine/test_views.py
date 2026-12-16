import json
import unittest
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

from contracts import default_rules
import setting
from state import advance, initial, normalize, switch_control
import story
from test_package_fixtures import manifest, manifest_for, package_uuid, resource
from test_solo import edit_story
from native_db import temporary
import timeline as tree
import view_ir as ir
from view_sdk import Module, field
import views


def turn(**data):
    return {'input': '观察', 'minutes': 1, 'narration': '一阵风吹过。', **data}


class ViewTest(unittest.TestCase):
    def config(self, story='old-town', **packages):
        return edit_story(self, story, **packages)

    def timeline(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, initial())
        return db

    def execute(self, db, *argv):
        lines = []
        args = story.command_parser().parse_args(argv)
        story.execute(db, Path('test.sqlite'), args, emit=lambda *parts: lines.append(' '.join(map(str, parts))))
        return '\n'.join(lines)

    def test_layout_privacy_and_short_pose(self):
        start = initial()
        self.assertNotIn('白色平角内裤', views.render(start))
        self.assertNotIn('12,000', views.render(start))
        self.assertIn('12,000', views.render(switch_control(start, 'anna')))
        draft = turn(changes={'characters': {'anna': {'pose': '扶着门。', 'pose_brief': '扶门。'}}})
        state = advance(start, draft)
        text = views.render(state)
        self.assertTrue(text.startswith(draft['narration'] + '\n\n---'))
        self.assertIn('扶门。', text)
        self.assertNotIn('扶着门。', text)
        changed = advance(state, turn(changes={'characters': {'anna': {'pose': '抬起头。'}}}))
        self.assertIn('抬起头。', views.render(changed))
        self.assertNotIn('扶门。', views.render(changed))
        self.assertNotIn('一阵风', views.render(changed, body=False))
        self.assertNotIn('下一步', views.render(advance(start, turn(changes={'memory': {'next': '下一步'}}))))

    def test_no_story_view_and_hidden_bindings(self):
        config = self.config()
        config.views = ir.Views()
        state = advance(initial(), turn())
        self.assertEqual(views.render(state).count('一阵风吹过。'), 1)
        config.views = ir.Views.model_validate({'turn': {'children': [{'widget': 'ui.Narration'},
            {'widget': 'story.Test', 'repeat': 'visible_others'}]},
            'widgets': {'story.Test': {'children': [{'field': 'cash'}, {'field': 'mind.stress'}]}}})
        self.assertNotIn('story.Test', views.ViewRegistry(state).entries)
        state = advance(initial(), turn())
        self.assertEqual(views.render(state), '一阵风吹过。')
        scene_break = advance(state, turn(narration=[{'type': 'narrative.SceneBreak'}]))
        self.assertEqual(views.render(scene_break), '---')

    def test_cycle_wrong_type_and_duplicate_narration(self):
        config = self.config()
        for node in [{'widget': 'ui.Narration'}, {'widget': 'story.Test'}, {'widget': 'unknown.Missing'},
                     {'field': 'pose', 'renderer': 'ui.Progress'}, {'field': 'pose', 'below': 3},
                     {'field': 'missing'}, {'field': 'gaze_scene'}, {'field': 'pose', 'fallback': 'cash'},
                     {'field': 'pose', 'fallback': 'gaze_scene'}, {'field': 'mind.stress', 'renderer': 'ui.Money'}]:
            config.views = ir.Views.model_validate({'turn': {'children': [{'widget': 'ui.Narration'},
                {'widget': 'story.Test'}]}, 'widgets': {'story.Test': {'children': [node]}}})
            with self.subTest(node=node), self.assertRaises(ValueError):
                initial()

    def test_view_package_typed_resource_and_dependencies(self):
        package = manifest_for('magic_ui')
        version = package['requires'].pop('magic')
        magic_id = package['dependency_ids'].pop('magic')
        config = self.config('herbalist', magic_ui=package)
        config.content.append('magic_ui')
        config.views.turn.children.insert(1, ir.Include(widget='magic_ui.CasterStatus'))
        with self.assertRaisesRegex(ValueError, '类型包依赖'):
            initial(story_id='herbalist')
        package['requires']['magic'] = version
        package['dependency_ids']['magic'] = magic_id
        start = initial(story_id='herbalist')
        self.assertEqual(start['definitions']['modules']['magic']['version'], version)
        self.assertNotIn('魔力', views.render(start))
        mana = {'mana': {'current': 20, 'capacity': 40}}
        draft = turn(components={'character:traveler': {'magic.Caster': mana}})
        state = advance(start, draft)
        self.assertIn('◆◆◆◆◆◇◇◇◇◇` 20/40', views.render(state))
        self.assertNotIn('魔力', views.render(switch_control(state, 'keeper')))
        registry = views.ViewRegistry(state)
        self.assertIn('magic_ui.ManaBar', registry.inspect('dependencies', 'magic_ui.CasterStatus')['dependencies'])
        self.assertIn('magic_ui.CasterStatus', registry.inspect('usages', 'magic_ui.ManaBar')['usages'])
        config.views.turn.children[1] = field('magic.Caster.mana')
        self.assertIn('◆◆◆◆◆◇◇◇◇◇` 20/40', views.render(state))
        self.assertIn('█████░░░░░` 20/40', views.render(advance(initial(story_id='herbalist'), draft)))

    def test_history_keeps_block_contract_and_layout(self):
        config = self.config()
        config.views = ir.Views(blocks={'story.Note': 'bold', 'story.Other': 'plain'},
                                turn=ir.Widget(children=[ir.Narration(widget='ui.Narration', style='novel')]))
        db = self.timeline()
        draft = turn(narration=[{'type': 'story.Note', 'text': '来信'}, {'type': 'narrative.Action', 'text': '拆开'}])
        first = tree.play(db, draft)
        config.views.blocks['story.Note'] = 'quote'
        config.views.turn = ir.Widget(children=[ir.Narration(widget='ui.Narration', style='script')])
        second = tree.play(db, draft)
        self.assertEqual(views.render(advance(initial(), draft)), '> 来信\n\n（拆开）')
        config.views.blocks.clear()
        with patch.object(setting, 'view_packages', side_effect=AssertionError('读取快照不应链接视图')):
            old = tree.load(db, first)
            new = tree.window(db, second)
        self.assertEqual(old['turn']['narrative_blocks'], {'story.Note': 'bold'})
        self.assertEqual(new['turn']['narrative_blocks'], old['turn']['narrative_blocks'])
        self.assertEqual(views.render(old), '**来信**\n\n拆开')
        self.assertEqual(views.render(new), views.render(old))
        with self.assertRaisesRegex(ValueError, '未声明'):
            tree.play(db, turn(narration=[{'type': 'story.Missing', 'text': '来信'}]))
        self.assertEqual(tree.active(db)[1], second)
        with self.assertRaisesRegex(ValueError, '未声明'):
            advance(initial(), draft)
        # A damaged block contract is not a layout failure. Neither case can invent a format.
        damaged = tree.load(db, first)
        del damaged['turn']['narrative_blocks']
        with self.assertRaisesRegex(ValueError, '契约'):
            normalize(damaged)
        self.assertNotIn('narrative_blocks', damaged['turn'])
        damaged['turn']['narrative_blocks'] = {}
        with self.assertRaisesRegex(ValueError, '契约'):
            normalize(damaged)
        self.assertEqual(tree.load(db, first), old)

    def test_missing_package_does_not_block_show_context_or_plain_turn(self):
        module = Module('demo', '1.0.0')
        module.block('Note', 'italic')
        raw = module.package.model_dump(mode='json', exclude_defaults=True)
        package = manifest('demo', resource('demo.Views', 'narrative.Views', raw), builtins=('narrative',))
        config = self.config(demo=package)
        config.content.append('demo')
        db = self.timeline()
        draft = turn(narration=[{'type': 'demo.Note', 'text': '来信'}])
        node = tree.play(db, draft)
        before = json.loads(self.execute(db, 'show', '--json'))
        package['requires']['missing'] = '1.0.0'
        package['dependency_ids']['missing'] = package_uuid('missing')
        after = json.loads(self.execute(db, 'show', '--json'))
        self.assertEqual(before['version'], after['version'])
        self.assertEqual(before['snapshot'], after['snapshot'])
        self.assertIn(after['version'], self.execute(db, 'context'))
        info = json.loads(self.execute(db, 'views', 'describe', 'demo.Note'))
        self.assertNotIn('fallback', info)
        self.assertEqual(info['definition'], 'italic')
        with self.assertRaisesRegex(ValueError, 'missing.*资源包不存在'):
            initial()
        repeated = tree.play(db, draft)
        self.assertEqual(tree.load(db, repeated)['turn']['narrative_blocks'], {'demo.Note': 'italic'})
        continued = tree.play(db, turn())
        self.assertEqual(tree.load(db, continued)['turn']['narrative_blocks'], {})
        shown = self.execute(db, 'show', '--node', str(node))
        self.assertEqual(shown.count('*来信*'), 1)
        self.assertNotIn('资源包不存在', shown)
        self.assertNotIn('12,000', shown)
        self.assertNotIn('fallback', json.loads(self.execute(db, 'views', 'list')))

    def test_incompatible_story_binding_falls_back_only_on_display(self):
        config = self.config()
        db = self.timeline()
        node = tree.play(db, turn())
        before = self.execute(db, 'views', 'list')
        config.views.turn.children.append(field('missing'))
        state = tree.load(db, node)
        self.assertEqual(self.execute(db, 'views', 'list'), before)
        with self.assertRaisesRegex(ValueError, 'missing'):
            initial()
        # Only a bad binding in the node itself should trigger display fallback.
        data = state['resources']['catalog']['resources']['saint_petersburg.Story']['data']
        data['views']['turn']['children'].append({'field': 'missing'})
        with self.assertRaisesRegex(ValueError, 'missing'):
            views.ViewRegistry(state)
        info = views.ViewRegistry.for_display(state).inspect('list')
        self.assertTrue(info['fallback'])
        self.assertIn('missing', info['diagnostics'][0])
        self.assertIn('一阵风吹过。', views.render(state))

    def test_local_widget_history(self):
        config = self.config()
        db = self.timeline()
        definitions = {'types': {'local.Energy': {'base': 'std.Resource', 'capacity': 20}},
                       'properties': {'local.power': {'type': 'local.Energy', 'label': '电量', 'audience': 'self'}},
                       'components': {'local.Battery': {'properties': {'charge': 'local.power'}}}}
        component = {'charge': {'current': 5, 'capacity': 20}}
        widgets = {'local.Charge': {'slot': 'effects', 'children': [{'field': 'local.Battery.charge'}]}}
        draft = turn(view_widgets=widgets, definitions=definitions,
                     components={'character:tursom': {'local.Battery': component}})
        Draft202012Validator(default_rules().schema('turn')).validate(draft)
        node = tree.play(db, draft)
        rendered = views.render(tree.window(db, node))
        self.assertIn('5/20', rendered)
        self.assertEqual(rendered.count('电量'), 1)
        with self.assertRaisesRegex(ValueError, '重复定义'):
            tree.play(db, turn(view_widgets=widgets))
        extra = {f'local.Meter{i}': widgets['local.Charge'] for i in range(32)}
        with self.assertRaisesRegex(ValueError, '临场控件过多'):
            tree.play(db, turn(view_widgets=extra))
        removed = tree.play(db, turn(components={'character:tursom': {'local.Battery': None}}))
        self.assertNotIn('电量', views.render(tree.load(db, removed)))
        self.assertEqual(views.render(tree.load(db, node)), rendered)
        config.views.turn = ir.Widget(children=[ir.Narration(widget='ui.Narration')])
        saved = tree.window(db, node)
        self.assertEqual(saved['view_widgets'], widgets)
        info = views.ViewRegistry.for_display(saved).inspect('list')
        self.assertNotIn('fallback', info)
        self.assertIn('local.Charge', info['entries'])
        self.assertEqual(views.render(saved), rendered)
        continued = tree.play(db, turn())
        self.assertEqual(tree.load(db, continued)['view_widgets'], widgets)
        another = turn(view_widgets={'local.Another': widgets['local.Charge']})
        self.assertIn('local.Another', tree.reader(db, continued).preview(another)['view_widgets'])
        without_slot = self.timeline()
        with self.assertRaisesRegex(ValueError, '插槽'):
            tree.reader(without_slot, 0).preview(draft)
        with self.assertRaisesRegex(ValueError, '插槽'):
            tree.play(without_slot, draft)
        self.assertEqual(tree.active(without_slot)[1], 0)
        incompatible = {**tree.load(without_slot, 0), 'view_widgets': widgets}
        info = views.ViewRegistry.for_display(incompatible).inspect('list')
        self.assertIn('effects', info['diagnostics'][0])
        self.assertNotIn('local.Charge', info['entries'])
        self.assertEqual(views.render(tree.load(db, node)), rendered)
        tree.mark(db, '另一条线', 0, branch=True)
        self.assertEqual(tree.load(db, tree.play(db, turn()))['view_widgets'], {})
        for slot, key in [('unknown', 'local.Charge'), ('effects', 'story.Charge')]:
            with self.assertRaisesRegex(ValueError, '插槽'):
                tree.play(db, {**draft, 'view_widgets': {key: {**widgets['local.Charge'], 'slot': slot}}})

    def test_sdk(self):
        module = Module('demo', '1.0.0')
        money = module.renderer('Money', base='ui.Badge', accepts='std.Money')
        module.widget('Wallet', children=[field('cash', renderer=money)])
        module.block('Message', 'quote')
        with patch.object(Path, 'write_text') as output:
            module.compile('views.json')
        raw = json.loads(output.call_args.args[0])
        Draft202012Validator(ir.Package.model_json_schema()).validate(raw)
        self.assertEqual(ir.Package.model_validate(raw), module.package)
        package = manifest('demo', resource('demo.Views', 'narrative.Views', raw), builtins=('narrative',))
        config = self.config(demo=package)
        config.content.append('demo')
        self.assertIn(module.package, setting.view_packages(config))
