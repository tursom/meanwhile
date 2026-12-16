"""Offline tests: mock the model, use only an isolated loopback game server."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import guidance_cli as cli


MODEL = 'venice/glm-5-3-flash-uncensored'
VERSION = 'abcd1234abcd1234'


class CommandBoundary(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.service = SimpleNamespace(url='http://127.0.0.1:39999', tokens={'game': 'private-token'})
        self.executor = cli.Executor(self.root, self.service)
        self.process = self.enterContext(patch.object(subprocess, 'run'))
        self.process.return_value = subprocess.CompletedProcess([], 0, 'ok', '')

    def call(self, command):
        return self.executor.execute(0, command)

    def test_denial_classification_without_command_text(self):
        from evaluation.runner import Runner
        runner = self.executor.runner = Runner('test', cli.blind.CLIENT, self.executor.cwd, {})
        for command, code in [('env', 'DENIED_NON_CLI'), ('client/story private-command', 'DENIED_CLI_ARGS'),
                              ('client/story look && env', 'DENIED_COMMAND_CHAIN'),
                              ('client/story draft text; client/story draft time 2', 'DENIED_COMMAND_CHAIN'),
                              ('client/story draft text private\ntext', 'DENIED_UNQUOTED_MULTILINE'),
                              ('client/story draft text 「private」', 'DENIED_UNQUOTED_MULTILINE'),
                              ('client/story draft text > private', 'DENIED_BAD_REDIRECT'),
                              ('client/story draft text < private', 'DENIED_BAD_REDIRECT'),
                              ('client/story draft text `private`', 'DENIED_SHELL_SUBSTITUTION'),
                              ('client/story draft text $(private)', 'DENIED_SHELL_SUBSTITUTION'),
                              ('client/story draft text <<EOF\nprivate', 'DENIED_INPUT'),
                              ('client/story graph preview --file private.json', 'DENIED_FILE')]:
            self.assertEqual(self.call(command)['exit'], 126)
            self.assertEqual(runner.events[-1]['data'], {'error_code': code})
        self.assertNotIn('private', str(runner.events))
        self.process.assert_not_called()

    def test_literal_heredoc_punctuation_is_data(self):
        self.assertEqual(self.call("client/story draft text --stdin <<'END'\n「原文; && >」\nEND")['exit'], 0)
        self.assertEqual(self.process.call_args.kwargs['input'], '「原文; && >」\n')

    def test_no_ambient_environment_or_path_control(self):
        blocked = [
            'env', 'bash -c id', 'cat AGENTS.md', 'cat /etc/passwd', 'echo $STORY_TOKEN',
            'client/story; id', 'client/story && id', 'client/story\nid', 'client/story | head',
            'client/story `id`', 'client/story $(id)', 'client/story < file', 'client/story > /tmp/out',
            'client/story --url=https://example.org list', 'client/story -url=x list',
            'client/story --save 其他档 context', 'client/story --branch side context',
            'client/story --guide tokens create', 'client/story pro"mpts" list',
            'client/story author apply v', 'client/story workshop', 'client/story management',
            'client/story me', 'client/story length 200', 'client/story new', 'client/story --json -url=x list',
            'client/story "--guide list"', 'client/story --request-id --url list',
            'client/story draft input --stdin <<< $HOME', 'client/story draft new --stdin <<EOF\nx\nEOF\nid',
            'client/story draft text <<EOF\nx\nEOF\nid\nEOF', 'client/story draft text <<EOF\n`id`\nEOF',
            'cat > ../f.json <<EOF\n{}\nEOF', 'echo [] > f.json', 'echo {} > .env',
            'client/story graph preview --file=/tmp/a.json', 'client/story graph preview --file unknown.json',
            f'client/story commit {VERSION} ../draft.json', f'client/story commit {VERSION} /proc/self/environ',
            f'client/story commit {VERSION} story.json', 'client/story submit --revision 1 --file secret',
            'client/story look\x00', 'client/story ' + 'x' * 65536,
        ]
        (self.executor.cwd / 'story.json').write_text('{}')
        for command in blocked:
            with self.subTest(command=command[:80]):
                self.assertEqual(self.call(command)['exit'], 126)
                self.assertEqual(self.executor.trace[-1]['error_code'], 'DENIED')
        self.process.assert_not_called()
        self.assertNotIn('STORY_TOKEN', str(self.executor.trace))
        self.assertNotIn('unknown.json', str(self.executor.trace))

    def test_workspace_and_raw_stdin(self):
        text = '我用  咖啡机。'
        for command, data in [
            ('client/story', ''), ('client/story look', ''), ('client/story draft new', ''),
            (f"printf '%s' '{text}' | client/story draft new --stdin", text),
            (f"client/story draft input --stdin <<'EOF'\n{text}\nEOF", text + '\n'),
            (f"client/story draft text --stdin <<< '{text}'", text + '\n'),
            (f"echo -n '{text}' | client/story draft text", text), ('client/story draft time 2', ''),
            ('client/story action prepare --device brewer --ingredient grounds --recipe brew', ''),
            ('client/story action give --item traveler_gear_0 --to keeper', ''),
            ('client/story preview', ''), ('client/story reply source_1 --match', ''),
            ('client/story submit --revision 4', ''), ('client/story recover', ''),
            ('client/story draft --help', ''), ('client/story draft status', ''), ('client/story draft action', ''),
            ('client/story draft action prepare --help', ''), ('client/story draft preview d1', ''),
            ("client/story --guide --save '测试档' --branch main draft reply d1 source_1 --match", ''),
            ('client/story draft submit d1 --revision 5', ''), ('client/story draft recover d1', ''),
        ]:
            with self.subTest(command=command), patch.dict(os.environ, STORY_MANAGE_TOKEN='bad', HTTPS_PROXY='bad'):
                self.assertEqual(self.call(command), dict(exit=0, text='ok'))
                args, kwargs = self.process.call_args
                self.assertEqual(args[0][0], cli.blind.CLIENT)
                self.assertFalse(kwargs['shell'])
                self.assertEqual(kwargs['input'], data)
                self.assertEqual(kwargs['env'], dict(HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / 'config'),
                                                      STORY_URL=self.service.url, STORY_TOKEN='private-token'))
        self.assertNotIn(text, str(self.executor.trace))
        self.assertNotIn('traveler_gear_0', str(self.executor.trace))

    def test_json_is_private_reusable_and_not_a_filesystem(self):
        name = 'private.json'
        path = self.executor.cwd / name
        self.assertEqual(self.call(f'cat <<JSON > {name}\n{{"a":1}}\nJSON')['exit'], 0)
        self.process.assert_not_called()

        def invoke(argv, **kwargs):
            self.assertEqual(argv[-1], name)
            self.assertEqual(json.loads(path.read_text()), {'a': 1})
            return subprocess.CompletedProcess([], 0, 'ok', '')

        self.process.side_effect = invoke
        for op in ['graph preview --brief --file', f'commit {VERSION}']:
            self.assertEqual(self.call(f'client/story {op} {name}')['exit'], 0)
            self.assertFalse(path.exists())
        path.symlink_to(self.root / 'outside')
        self.assertNotEqual(self.call(f'client/story commit {VERSION} {name}')['exit'], 0)
        self.assertFalse((self.root / 'outside').exists())
        self.assertEqual(self.process.call_count, 2)
        self.assertNotIn(name, str(self.executor.trace))
        self.assertNotIn(VERSION, str(self.executor.trace))

    def test_output_and_diagnostics(self):
        self.process.return_value.stderr = 'private-token'
        self.assertNotIn('private-token', str(self.call('client/story')))
        self.assertEqual(self.executor.trace[-1]['error_code'], 'FILTERED')
        self.process.return_value = subprocess.CompletedProcess([], 1, '', 'story: [STALE_BASE] private-detail')
        self.assertEqual(self.call('client/story submit --revision 2')['exit'], 1)
        self.assertEqual(self.executor.trace[-1]['error_code'], 'STALE_BASE')
        self.process.side_effect = subprocess.TimeoutExpired('private-detail', 1)
        self.assertEqual(self.call('client/story look')['exit'], 124)
        self.assertNotIn('private', str(self.executor.trace))
        self.assertTrue(all(row['elapsed_ms'] >= 0 for row in self.executor.trace))


class BlindSession(unittest.TestCase):
    def test_requested_command(self):
        with patch.object(cli, 'run', return_value=dict(passed=False)) as run, redirect_stdout(StringIO()):
            self.assertEqual(cli.main(['kitchen', '--model', MODEL]), 1)
        run.assert_called_once_with('kitchen', MODEL)

    @unittest.skipUnless(shutil.which('node'), 'Node required for model transport')
    def test_no_agent_session_or_preload(self):
        # The temporary package is the entire SDK for the test. Never resolve Pi, user
        # configuration, credentials or a real model, even if a check fails.
        fake = r'''
import assert from 'node:assert/strict';
assert.equal(process.permission.has('net'), false);
assert.equal(process.permission.has('child'), false);
assert.equal(process.permission.has('fs.read', '/etc/passwd'), false);
assert.equal(process.permission.has('fs.write'), false);
export function createBashToolDefinition(cwd, opts) {
    assert.equal(opts.exposeSessionEnvironment, false);
    assert.throws(() => opts.operations.exec());
    return { name: 'bash', parameters: {} };
}
let n = 0;
export const ModelRuntime = {
    create(opts) { assert.equal(opts.allowModelNetwork, false); return this; },
    getModel(p, m) { assert.equal(p + '/' + m, 'venice/glm-5-3-flash-uncensored'); return m; },
    completeSimple(model, { systemPrompt, messages, tools }) {
        assert.equal(process.env.STORY_TOKEN, undefined);
        assert.equal(systemPrompt, '你是游戏主持人，先用 bash 无参数运行 client/story 阅读入口，按返回的 CLI 引导完成玩家请求，把决定留给玩家。');
        assert.deepEqual(tools.map(t => t.name), ['bash']);
        if (n++ === 0) {
            assert.equal(messages.length, 1);
            assert.equal(messages[0].content, '玩家原文');
            return {role:'assistant', stopReason:'toolUse', content:[
                {type:'toolCall', name:'bash', arguments:{command:'client/story'}, id:'a'}]};
        }
        if (n === 2) assert.equal(messages.at(-1).content[0].text, 'CLI输出');
        else assert.equal(messages.at(-1).content, '第二条');
        return {role:'assistant', stopReason:'stop', content:[{type:'text', text:'模型回答'}]};
    }
};'''
        sdk = Path(self.enterContext(TemporaryDirectory()))
        (sdk / 'dist/core').mkdir(parents=True)
        (sdk / 'dist/index.js').write_text(fake)
        (sdk / 'dist/core/auth-storage.js').write_text('export class ReadOnlyAuthStorage {}')
        with patch.object(cli, 'sdk_path', return_value=sdk), patch.dict(os.environ, STORY_TOKEN='private'), \
                cli.model_session(MODEL, offline=True) as answer:
            calls = []

            def execute(command):
                calls.append(command)
                return dict(text='CLI输出', exit=0)

            self.assertEqual(answer('玩家原文', execute), '模型回答')
            self.assertEqual(answer('第二条', execute), '模型回答')
            self.assertEqual(calls, ['client/story'])

    def test_cannot_claim_success_or_fake_context(self):
        def predict(player, execute):
            execute('client/story --url=private list')
            return '安娜正在整理药草。'

        with patch.object(cli, 'model_session', side_effect=AssertionError), patch.object(subprocess, 'run') as proc:
            result = cli.run('ordinary', 'stub', predict=predict)
        proc.assert_not_called()
        self.assertFalse(result['passed'])
        self.assertEqual(result['steps'], [0, 0, 0])
        self.assertFalse(result['checks']['read_context'])
        self.assertTrue(result['checks']['activity'])
        self.assertNotIn('private', str(result))
        self.assertNotIn('安娜', str(result))

    def test_limit_and_no_partial_answer(self):
        def loop(player, execute):
            for _ in range(cli.LIMIT + 1):
                execute('id')

        result = cli.run('kitchen', 'stub', predict=loop)
        self.assertEqual(result['checks'], {'within_limit': False})
        self.assertEqual(result['calls'], cli.LIMIT)
        self.assertEqual(result['writes'], 0)


@unittest.skipUnless(cli.blind.CLIENT.is_file(), 'build client/story first')
class RealClient(unittest.TestCase):
    def test_classify_input_without_returning_text(self):
        for actual, expected in [(None, 'missing'), ('a', 'exact'), ('a\n', 'extra_newline'),
                                 (' a', 'outer_whitespace'), ('b', 'changed')]:
            self.assertEqual(cli.input_match(actual, 'a'), expected)

    def test_kitchen_workspace(self):
        def predict(player, execute):
            def call(command):
                result = execute(command)
                self.assertEqual(result['exit'], 0, result['text'][:120])
                return result['text']

            call('client/story')
            call('client/story look')
            call('client/story draft --help')
            call(f"printf '%s' '{player}' | client/story draft new --stdin")
            call("printf '%s' '台面上多了一杯咖啡。' | client/story draft text --stdin")
            call('client/story draft time 2')
            call('client/story draft action prepare --device brewer --ingredient grounds --recipe brew')
            self.assertIn('source_1', call('client/story draft preview'))
            call('client/story draft reply source_1 --match')
            preview = json.loads(call('client/story --json draft preview'))
            revision = preview['data']['revision']
            receipt = json.loads(call(f'client/story --json draft submit d1 --revision {revision}'))
            self.assertEqual(json.loads(call('client/story --json draft recover'))['rendered'], receipt['rendered'])
            return receipt['rendered']

        result = cli.run('kitchen', 'stub', predict=predict)
        self.assertTrue(result['passed'], result['checks'])
        self.assertEqual(result['attempts'], 1)
        self.assertEqual([row['contexts'] for row in result['trace'] if 'contexts' in row], [['full']])

    def exercise(self, case, *, tamper=False):
        messages = cli.blind.CASES[case][1]
        history = []
        cursor = ''

        def predict(player, execute):
            nonlocal cursor
            index = len(history)
            history.append(player)

            def story(command, obj=None):
                if obj is not None:
                    command += " <<'JSON'\n" + json.dumps(obj, ensure_ascii=False) + '\nJSON'
                result = execute('client/story ' + command)
                self.assertEqual(result['exit'], 0, command.split()[0])
                return result['text']

            ctx = json.loads(story('--json context' + (' --since ' + cursor if cursor else '')))
            cursor = ctx['cursor']
            if case == 'ordinary' and index == 0:
                return '安娜正在整理药草。'
            turn = dict(input='错误原文' if tamper else player, minutes=1, narration='安娜抬头看了看。')
            if case == 'give' and index == 1:
                roles = dict(actor='character:traveler', recipient='character:keeper', item='item:traveler_gear_0')
                turn['actions'] = [dict(id='give', type='inventory.Give', roles=roles, params={})]
            if case == 'kitchen':
                turn.update(minutes=2, narration='台面上多了一杯咖啡。', actions=[dict(
                    id='prepare', type='building.Prepare', roles=dict(actor='character:player', ingredient='item:grounds'),
                    params=dict(item='machine', detail='brewer', product='drink', recipe='brew'))])
                preview = 'graph preview --brief'
                first = json.loads(story(preview, turn))
                task, = first['building']['requests']
                turn = dict(protocol='building/1', draft=turn, replies={task['task_id']: task['reply']})
                checked = json.loads(story(preview, turn))
                turn['ticket'] = checked['building']['ticket']
            view = story('--render commit ' + ctx['version'], turn)
            return '改写了' if tamper else view

        with patch.object(cli, 'model_session', side_effect=AssertionError):
            report = cli.run(case, 'stub', predict=predict)
        self.assertEqual(history, messages)
        self.assertNotIn(messages[-1], str(report))
        return report

    def test_all_three_disposable_fixtures(self):
        for case in cli.CASES:
            with self.subTest(case=case):
                report = self.exercise(case)
                self.assertTrue(report['passed'], report['checks'])

    def test_no_input_injection_or_direct_delivery(self):
        report = self.exercise('give', tamper=True)
        self.assertEqual(report['writes'], 2)
        self.assertFalse(report['checks']['input'])
        self.assertEqual(report['inputs'], ['changed', 'changed'])
        self.assertFalse(report['checks']['view'])
        self.assertTrue(report['checks']['book'])
