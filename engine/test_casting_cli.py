"""Exercise the casting CLI against private slots, never the live saves."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import story


CONFIG = {'replace': {'teacher': {'card': 'shared.anna', 'adaptation': 'role'}}}


class CastingCLI(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.slots = root / 'saves'
        self.marker = self.slots / 'CURRENT'
        self.enterContext(patch.multiple(story, SLOTS=self.slots, ACTIVE=self.marker))
        self.config = root / '选角.json'
        self.config.write_text(json.dumps(CONFIG), encoding='utf-8')

    def cli(self, *args, stdin=''):
        output = StringIO()
        with (patch.object(sys, 'argv', ['story.py', *map(str, args)]), redirect_stdout(output),
              patch.object(sys, 'stdin', StringIO(stdin))):
            story.main()
        return output.getvalue()

    def test_options_and_preview_without_slot_access(self):
        common = ('--story', 'daycare', '--start', '雨天晚接')
        options = json.loads(self.cli('casting', 'options', *common))
        self.assertIn('teacher', options['slots'])
        self.assertIn('shared.anna', options['cards'])
        preview = json.loads(self.cli('casting', 'preview', *common, '--player', 'daycare.Child', '--seed', '0',
                                      '--answers', '-', '--casting', self.config, stdin='{"name":"小树"}'))
        self.assertEqual(preview['seed'], 0)
        self.assertEqual(preview['cast']['child']['name'], '小树')
        self.assertEqual(preview['cast']['teacher']['card'], 'shared.anna')
        self.assertFalse(self.slots.exists())

    def test_inspect_and_reuse_initial_preset(self):
        profile = {'identity': {'name': '木木'}, 'supplement': 'private-cli-note'}
        plan = {'initial': {'characters': {'child': {'profile': profile}}}}
        self.cli('preset', 'save', '改名', '--casting', '-', stdin=json.dumps(plan))
        args = ('--story', 'daycare', '--preset', '改名', '--seed', '7')
        inspected = json.loads(self.cli('casting', 'preview', *args, '--inspect'))
        initial = inspected.pop('initial')
        self.assertEqual(initial['characters']['child']['profile']['supplement'], profile['supplement'])
        public = self.cli('casting', 'preview', *args)
        self.assertNotIn(profile['supplement'], public)
        self.assertEqual(json.loads(public), inspected)
        self.assertEqual(inspected['cast']['child']['name'], '木木')
        self.assertFalse(self.marker.exists())
        self.cli('new', '甲', *args)
        snapshot = json.loads(self.cli('show', '--json'))['snapshot']
        self.assertEqual(snapshot['characters']['child']['profile']['identity']['name'], '木木')

    def test_package_switch_combines_with_preset(self):
        self.cli('preset', 'save', '魔法', '--casting', '-', stdin='{"packages":["magic_ui"]}')
        args = ('--story', 'daycare', '--preset', '魔法', '--package', 'demo', '--package', 'life')
        preview = json.loads(self.cli('casting', 'preview', *args))
        self.assertTrue({'magic_ui', 'magic', 'demo', 'life'} <= preview['packages'].keys())
        self.cli('new', '组合', *args)
        catalog = json.loads(self.cli('show', '--json'))['snapshot']['resources']['catalog']
        self.assertEqual(catalog['packages'].keys(), preview['packages'].keys())
        self.assertEqual(json.loads(self.cli('preset', 'list'))['魔法']['packages'], ['magic_ui'])

    def test_inspect_only_on_preview_and_no_system_overrides(self):
        for command in [('new', '甲'), ('casting', 'options'), ('preset', 'save', '甲', '--casting', self.config)]:
            with self.subTest(command=command), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                self.cli(*command, '--inspect')
            self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.slots.exists())
        for command in [('casting', 'preview', '--inspect'), ('new', '甲')]:
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.cli(*command, '--story', 'daycare', '--casting', '-',
                         stdin='{"initial":{"world":{"elapsed_minutes":99}}}')
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.slots / '甲.sqlite').exists())

    def test_new_from_file_and_stdin(self):
        answers = self.config.with_name('答案.json')
        answers.write_text('{"name":"小树"}', encoding='utf-8')
        for name, source in [('甲', self.config), ('乙', '-')]:
            with self.subTest(source=source):
                self.cli('new', name, '--story', 'daycare', '--control', 'teacher', '--answers', answers,
                         '--casting', source, stdin=json.dumps(CONFIG) if source == '-' else '')
                state = json.loads(self.cli('show', '--json'))['snapshot']
                self.assertEqual(self.marker.read_text(encoding='utf-8'), name + '\n')
                self.assertEqual(state['controlled_id'], 'teacher')
                self.assertEqual(state['characters']['teacher']['profile']['id'], 'shared.anna')
                self.assertEqual(state['characters']['child']['profile']['identity']['name'], '小树')

    def test_preset_round_trip_and_lock_boundary(self):
        with patch.object(story.archive, 'locked', side_effect=AssertionError('unexpected save lock')):
            self.assertEqual(json.loads(self.cli('preset', 'list')), {})
            self.cli('preset', 'save', '替班', '--casting', '-', stdin=json.dumps(CONFIG))
            with self.assertRaises(ValueError):
                self.cli('preset', 'save', '替班', '--casting', self.config)
            self.cli('preset', 'save', '替班', '--casting', self.config, '--overwrite')
            presets = json.loads(self.cli('preset', 'list'))
            self.assertEqual(presets['替班']['replace']['teacher']['card'], 'shared.anna')
            preview = self.cli('casting', 'preview', '--story', 'daycare', '--preset', '替班', '--seed', '7')
            self.assertEqual(json.loads(preview)['cast']['teacher']['card'], 'shared.anna')
        self.assertFalse(self.marker.exists())
        self.cli('new', '甲', '--story', 'daycare', '--preset', '替班')
        self.cli('preset', 'delete', '替班')
        self.assertEqual(json.loads(self.cli('preset', 'list')), {})
        with self.assertRaisesRegex(ValueError, '预设不存在'):
            self.cli('new', '乙', '--story', 'daycare', '--preset', '替班')
        self.assertFalse((self.slots / '乙.sqlite').exists())
        self.assertEqual(self.marker.read_text(encoding='utf-8'), '甲\n')
        state = json.loads(self.cli('show', '--json'))['snapshot']
        self.assertEqual(state['characters']['teacher']['profile']['id'], 'shared.anna')

    def test_admin_create_takes_data_not_paths(self):
        args = story.command_parser().parse_args(['new', '甲', '--story', 'daycare'])
        with story.archive.locked(self.slots):
            args.casting = str(self.config)
            with self.assertRaisesRegex(ValueError, 'JSON 对象'):
                story.create(story.slot('甲'), args)
            args.casting = CONFIG
            story.create(story.slot('甲'), args)
        state = json.loads(self.cli('show', '甲', '--json'))['snapshot']
        self.assertEqual(state['characters']['teacher']['profile']['id'], 'shared.anna')
        self.assertFalse(self.marker.exists())

    def test_invalid_cast_does_not_publish_or_switch(self):
        self.cli('new', '原档', '--story', 'daycare')
        with self.assertRaises(ValueError):
            self.cli('new', '新档', '--story', 'daycare', '--casting', '-', stdin='{"remove":["child"]}')
        self.assertEqual(self.marker.read_text(encoding='utf-8'), '原档\n')
        self.assertEqual(story.archive.names(self.slots), ['原档'])

    def test_sources_conflict_before_reading(self):
        for command in [('new', '甲'), ('casting', 'preview')]:
            with self.subTest(command=command):
                with self.assertRaisesRegex(ValueError, '标准输入'):
                    self.cli(*command, '--answers', '-', '--casting', '-')
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                    self.cli(*command, '--casting', '-', '--preset', '替班')
                self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.slots.exists())

    def test_invalid_json_rejected_before_writes(self):
        for raw in ('', '{', 'null', '[]', '{"x":NaN}', '{"x":1e999}', r'{"x":"\ud800"}', '[' * 2000):
            with self.subTest(raw=raw[:20]), self.assertRaisesRegex(ValueError, '选角配置.*JSON'):
                self.cli('new', '甲', '--casting', '-', stdin=raw)
        duplicate = r'{"replace":{"teacher":{"card":"A","c\u0061rd":"B"}}}'
        for command in [('new', '甲', '--casting'), ('new', '甲', '--answers'),
                        ('casting', 'preview', '--casting'), ('preset', 'save', '替班', '--casting')]:
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, '重复字段'):
                self.cli(*command, '-', stdin=duplicate)
        self.config.write_bytes(b'\xff')
        with self.assertRaisesRegex(ValueError, '选角配置.*JSON'):
            self.cli('new', '甲', '--casting', self.config)
        with self.assertRaisesRegex(ValueError, '1 MiB'):
            self.cli('new', '甲', '--casting', '-', stdin=' ' * (1024 * 1024) + '{}')
        self.assertFalse(self.slots.exists())


if __name__ == '__main__':
    unittest.main()
