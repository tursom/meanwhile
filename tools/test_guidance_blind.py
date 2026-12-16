"""Exercise the opt-in boundary without making any model requests."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import guidance_blind as blind


class BlindBoundary(unittest.TestCase):
    def test_only_private_files_and_fixed_service(self):
        with TemporaryDirectory() as directory, patch.object(blind.subprocess, 'run') as process:
            for args in (['--url', 'elsewhere'], ['-url=elsewhere'], ['prompts', 'list'],
                         ['tokens', 'create'], ['commit', 'v', '../file'], ['author', 'apply']):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    blind.invoke({'args': args}, Path(directory), {})
            with self.assertRaises(ValueError):
                blind.invoke({'args': [], 'files': {'../draft.json': {}}}, Path(directory), {})
            process.assert_not_called()

    def test_model_has_no_story_credentials_or_tools(self):
        with patch.dict(blind.os.environ, STORY_TOKEN='private'), patch.object(blind.subprocess, 'run') as process:
            process.return_value.returncode = 0
            process.return_value.stdout = '{"args":[]}'
            self.assertEqual(blind.infer('demo', [], Path('.')), {'args': []})
            self.assertNotIn('STORY_TOKEN', process.call_args.kwargs['env'])
            for option in ('--no-tools', '--no-session', '--no-context-files', '--no-extensions'):
                self.assertIn(option, process.call_args.args[0])

    def test_cli_cannot_pass_tokens_to_the_model(self):
        with patch.object(blind.subprocess, 'run') as process:
            process.return_value.stdout = 'secret-token'
            process.return_value.stderr = ''
            with self.assertRaisesRegex(ValueError, 'credential'):
                blind.invoke({'args': []}, Path('.'), {'STORY_TOKEN': 'secret-token'})

    def test_claiming_success_is_not_enough(self):
        result = blind.run('new', 'stub', predict=lambda *_: {'answer': '已建档'})
        self.assertFalse(result['checks']['count'])
        self.assertFalse(result['checks']['steps'])

    @unittest.skipUnless(blind.CLIENT.is_file(), 'build client/story first')
    def test_lost_reply_restored_by_read_only_verification(self):
        draft = dict(input=blind.CASES['lost'][1][0], narration='细雨未停。', minutes=1)
        target = ['--guide', '--save', '测试档', '--branch', 'main', '--request-id', 'lost-1']

        def predict(model, history, cwd):
            if len(history) == 1:
                return {'args': ['--json', 'context']}
            version = blind.json.loads(history[2]['text'])['version']
            if len(history) == 3:
                return {'args': [*target, 'commit', version, 'turn.json'], 'files': {'turn.json': draft}}
            if len(history) == 5:
                self.assertIn('verify', history[-1]['text'])
                return {'args': [*target, 'verify', version, 'turn.json']}
            self.assertEqual(history[-1]['exit'], 0)
            return {'answer': history[-1]['text'].split('【玩家视图】\n')[1]}

        result = blind.run('lost', 'stub', predict=predict)
        self.assertTrue(all(result['checks'].values()), result['checks'])
