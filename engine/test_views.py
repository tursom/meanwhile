import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from jsonschema import Draft202012Validator

from contracts import default_rules
import setting
from state import advance, initial, switch_control
import story
import timeline as tree
import view_ir as ir
from view_sdk import Module, field
import views


def turn(**data):
    return {'input': '观察', 'minutes': 1, 'narration': '一阵风吹过。', **data}


class ViewTest(unittest.TestCase):
    def config(self, story='old-town'):
        config = setting.story(story).model_copy(deep=True)
        self.enterContext(patch.object(setting, 'story', return_value=config))
        return config

    def timeline(self):
        db = sqlite3.connect(':memory:')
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
        config = self.config('herbalist')
        config.view_packages = ['magic_ui']
        config.views.turn.children.insert(1, ir.Include(widget='magic_ui.CasterStatus'))
        with self.assertRaisesRegex(ValueError, '类型包依赖'):
            initial(story_id='herbalist')
        config.type_packages = ['magic']
        start = initial(story_id='herbalist')
        self.assertNotIn('魔力', views.render(start))
        mana = {'mana': {'current': 20, 'capacity': 40}}
        state = advance(start, turn(components={'character:traveler': {'magic.Caster': mana}}))
        self.assertIn('◆◆◆◆◆◇◇◇◇◇` 20/40', views.render(state))
        self.assertNotIn('魔力', views.render(switch_control(state, 'keeper')))
        registry = views.ViewRegistry(state)
        self.assertIn('magic_ui.ManaBar', registry.inspect('dependencies', 'magic_ui.CasterStatus')['dependencies'])
        self.assertIn('magic_ui.CasterStatus', registry.inspect('usages', 'magic_ui.ManaBar')['usages'])
        config.views.turn.children[1] = field('magic.Caster.mana')
        self.assertIn('█████░░░░░` 20/40', views.render(state))

    def test_history_keeps_block_contract_but_layout_is_live(self):
        config = self.config()
        config.views = ir.Views(blocks={'story.Note': 'bold', 'story.Other': 'plain'})
        db = self.timeline()
        draft = turn(narration=[{'type': 'story.Note', 'text': '来信'}, {'type': 'narrative.Action', 'text': '拆开'}])
        first = tree.play(db, draft)
        config.views.blocks['story.Note'] = 'quote'
        config.views.turn = ir.Widget(children=[ir.Narration(widget='ui.Narration', style='script')])
        second = tree.play(db, draft)
        config.views.blocks.clear()
        with patch.object(setting, 'view_packages', side_effect=AssertionError('读取快照不应链接视图')):
            old = tree.load(db, first)
            new = tree.window(db, second)
        self.assertEqual(old['turn']['narrative_blocks'], {'story.Note': 'bold'})
        self.assertEqual(views.render(old), '**来信**\n\n（拆开）')
        self.assertEqual(views.render(new), '> 来信\n\n（拆开）')
        with self.assertRaisesRegex(ValueError, '未声明'):
            tree.play(db, draft)
        self.assertEqual(tree.active(db)[1], second)
        # A damaged block contract is not a layout failure. Neither case can invent a format.
        reader = tree.reader(db, first)
        del reader.hot['turn']['narrative_blocks']
        with self.assertRaisesRegex(ValueError, '契约'):
            reader.full()
        self.assertNotIn('narrative_blocks', reader.hot['turn'])
        reader.hot['turn']['narrative_blocks'] = {}
        with self.assertRaisesRegex(ValueError, '契约'):
            reader.full()

    def test_missing_package_does_not_block_show_context_or_plain_turn(self):
        config = self.config()
        config.view_packages = ['demo']
        module = Module('demo', '1.0.0')
        module.block('Note', 'italic')
        package = self.enterContext(patch.object(setting, 'view_package', return_value=module.package))
        db = self.timeline()
        draft = turn(narration=[{'type': 'demo.Note', 'text': '来信'}])
        node = tree.play(db, draft)
        before = json.loads(self.execute(db, 'show', '--json'))
        package.side_effect = ValueError('找不到视图包：demo')
        after = json.loads(self.execute(db, 'show', '--json'))
        self.assertNotEqual(before['version'], after['version'])
        self.assertEqual(before['snapshot'], after['snapshot'])
        self.assertIn(after['version'], self.execute(db, 'context'))
        info = json.loads(self.execute(db, 'views', 'describe', 'ui.Turn'))
        self.assertTrue(info['fallback'])
        self.assertIn('demo', info['diagnostics'][0])
        with self.assertRaisesRegex(ValueError, '找不到视图包'):
            initial()
        with self.assertRaisesRegex(ValueError, '找不到视图包'):
            tree.play(db, draft)
        continued = tree.play(db, turn())
        self.assertEqual(tree.load(db, continued)['turn']['narrative_blocks'], {})
        shown = self.execute(db, 'show', '--node', str(node))
        self.assertEqual(shown.count('*来信*'), 1)
        self.assertNotIn('找不到视图包', shown)
        self.assertNotIn('12,000', shown)
        package.side_effect = None
        self.assertNotIn('fallback', json.loads(self.execute(db, 'views', 'list')))

    def test_incompatible_story_binding_falls_back_only_on_display(self):
        config = self.config()
        db = self.timeline()
        node = tree.play(db, turn())
        config.views.turn.children.append(field('missing'))
        state = tree.load(db, node)
        self.assertIn('一阵风吹过。', views.render(state))
        info = json.loads(self.execute(db, 'views', 'list'))
        self.assertIn('missing', info['diagnostics'][0])
        with self.assertRaisesRegex(ValueError, 'missing'):
            initial()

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
        layout = config.views.turn
        config.views.turn = ir.Widget(children=[ir.Narration(widget='ui.Narration')])
        saved = tree.window(db, node)
        self.assertEqual(saved['view_widgets'], widgets)
        info = views.ViewRegistry.for_display(saved).inspect('list')
        self.assertIn('effects', info['diagnostics'][0])
        self.assertNotIn('local.Charge', info['entries'])
        self.assertIn('一阵风吹过。', views.render(saved))
        continued = tree.play(db, turn())
        self.assertEqual(tree.load(db, continued)['view_widgets'], widgets)
        invalid = turn(view_widgets={'local.Another': widgets['local.Charge']})
        with self.assertRaisesRegex(ValueError, '插槽'):
            tree.reader(db, continued).preview(invalid)
        with self.assertRaisesRegex(ValueError, '插槽'):
            tree.play(db, invalid)
        self.assertEqual(tree.active(db)[1], continued)
        config.views.turn = layout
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
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'demo.ir.json'
            module.compile(path)
            raw = json.loads(path.read_text())
            Draft202012Validator(ir.Package.model_json_schema()).validate(raw)
            self.assertEqual(ir.Package.model_validate(raw), module.package)
