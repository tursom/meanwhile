"""Offline tests: mock the model, use only an isolated loopback game server."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import guidance_cli as cli
from meanwhile.server.testing_cli import parse
from meanwhile.server.testing_story import (GIVE, PREPARE, client, deliveries, query, rendered, reply,
                                            snapshot, story_fixture, turn, unpack)


MODEL = 'venice/glm-5-3-flash-uncensored'
CLI = 'client/story --workspace v2 --json '


class CommandBoundary(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.service = self.enterContext(story_fixture())
        self.rev = self.service.create_story('herbalist', 19, book=True)
        self.executor = cli.Executor(self.root, self.service)

    def call(self, command):
        return self.executor.execute(0, command)

    def test_denial_classification_without_command_text(self):
        from evaluation.runner import Runner
        runner = self.executor.runner = Runner('test', client(), self.executor.cwd, {})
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
                              (CLI + 'apply private.json', 'DENIED_FILE')]:
            self.assertEqual(self.call(command)['exit'], 126)
            self.assertEqual(runner.events[-1]['data'], {'error_code': code})
        self.assertNotIn('private', str(runner.events))
        self.assertFalse(self.service.take_calls())

    def test_literal_heredoc_punctuation_is_data(self):
        body = turn(self.rev, 'text', '「原文; && >」', '回应')
        text = json.dumps(body, ensure_ascii=False)
        cmd = CLI + "apply - <<'END'\n" + text + '\nEND'
        self.assertEqual(parse(cmd)[1], text + '\n')
        self.assertEqual(self.call(cmd)['exit'], 0)
        self.assertEqual(snapshot(self.service)['last']['player'], '「原文; && >」')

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
            CLI + 'apply ../draft.json', CLI + 'apply /proc/self/environ', CLI + 'query story.json',
            CLI + 'author-apply -', CLI + 'create -', CLI + 'branches -', CLI + 'query --file secret',
            CLI + '--workspace elsewhere query -', CLI + '--branch other apply -', CLI + 'query ../test.json',
            CLI + 'query - <<< ' + "'" + json.dumps(dict(query(), branch='other')) + "'",
            CLI + 'apply - <<< ' + "'" + json.dumps(turn(2, 'x', 'p', 'n', branch='other')) + "'",
            CLI + 'query - <<< ' + "'" + json.dumps(dict(query(), token={})) + "'",
            'client/story look\x00', 'client/story ' + 'x' * 65536,
        ]
        (self.executor.cwd / 'story.json').write_text('{}')
        for command in blocked:
            with self.subTest(command=command[:80]):
                self.assertEqual(self.call(command)['exit'], 126)
                self.assertEqual(self.executor.trace[-1]['error_code'], 'DENIED')
        self.assertFalse(self.service.take_calls())
        self.assertNotIn('STORY_TOKEN', str(self.executor.trace))
        self.assertNotIn('unknown.json', str(self.executor.trace))

    def test_workspace_and_raw_stdin(self):
        text = json.dumps(query())
        for command, data in [
            ('client/story', ''), (CLI + 'apply --help', ''), (CLI + 'query --help', ''), (CLI + 'resume --help', ''),
            (f"printf '%s' '{text}' | {CLI}query -", text),
            (f"{CLI}query - <<'EOF'\n{text}\nEOF", text + '\n'),
            (f"{CLI}--branch main query <<< '{text}'", text + '\n'),
            (f"echo -n '{text}' | {CLI}query", text),
        ]:
            with self.subTest(command=command), patch.dict(os.environ, STORY_MANAGE_TOKEN='bad', HTTPS_PROXY='bad'):
                self.assertEqual(self.call(command)['exit'], 0)
                self.assertEqual(parse(command)[1], data)
                self.assertEqual(self.executor.env, dict(HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / 'config'),
                                  STORY_URL=self.service.url, STORY_TOKEN=self.service.tokens['game']))
        self.assertNotIn(text, str(self.executor.trace))
        self.assertNotIn('traveler_gear_0', str(self.executor.trace))

    def test_json_is_private_reusable_and_not_a_filesystem(self):
        name = 'private.json'
        path = self.executor.cwd / name
        self.assertEqual(self.call(f'cat <<JSON > {name}\n{json.dumps(query())}\nJSON')['exit'], 0)
        self.assertFalse(self.service.take_calls())
        for _ in range(2):
            self.assertEqual(self.call(CLI + 'query ' + name)['exit'], 0)
            self.assertFalse(path.exists())
        path.symlink_to(self.root / 'outside')
        self.assertNotEqual(self.call(CLI + 'query ' + name)['exit'], 0)
        self.assertFalse((self.root / 'outside').exists())
        self.assertEqual(len(self.service.take_calls()), 2)
        self.assertNotIn(name, str(self.executor.trace))
        self.assertNotIn('eval.story.Context', str(self.executor.trace))

    def test_output_and_diagnostics(self):
        self.executor.secrets += ('Meanwhile',)
        self.assertNotIn('Meanwhile', str(self.call('client/story')))
        self.assertEqual(self.executor.trace[-1]['error_code'], 'FILTERED')
        stale = json.dumps(turn(1, 'private-detail', 'p', 'n'))
        self.assertEqual(self.call(CLI + "apply - <<< '" + stale + "'")['exit'], 1)
        self.assertEqual(self.executor.trace[-1]['error_code'], 'VERSION_CONFLICT')
        self.assertEqual(self.executor.execute(0, 'client/story', timeout=1e-9)['exit'], 124)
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
        assert.equal(process.env.PATH, undefined);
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
        # setup-node installs Node outside the fallback search path of a clean environment.
        with patch.object(os, 'defpath', str(sdk)), patch.object(cli, 'sdk_path', return_value=sdk), \
                patch.dict(os.environ, STORY_TOKEN='private'), \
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

        with patch.object(cli, 'model_session', side_effect=AssertionError):
            result = cli.run('ordinary', 'stub', predict=predict)
        self.assertTrue(all(row['exit'] == 126 for row in result['trace']))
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

            def run(op, body):
                call('cat > draft.json <<JSON\n' + json.dumps(body) + '\nJSON')
                return json.loads(call(CLI + op + ' draft.json'))

            self.assertIn('std.building.Prepare', call('client/story'))
            rev = run('query', query())['revision']
            body = turn(rev, 'kitchen', player, '台面上多了一杯咖啡。', 2, action=PREPARE, preview=True)
            first = run('apply', body)
            self.assertEqual(first['barriers'][0]['reason'], 'source_match')
            preview = run('resume', reply(first))
            self.assertEqual(preview['revision'], rev)
            self.assertEqual(deliveries(preview, 'building.process')[0]['product'], 'drink')
            body['batch']['preview'] = False
            receipt = run('resume', reply(run('apply', body)))
            self.assertEqual(rendered(run('query', query('Receipt', request='kitchen'))), rendered(receipt))
            return rendered(receipt)

        result = cli.run('kitchen', 'stub', predict=predict)
        self.assertTrue(result['passed'], result['checks'])
        self.assertEqual(result['attempts'], 1)
        self.assertEqual([row['contexts'] for row in result['trace'] if 'contexts' in row], [['full']])

    def exercise(self, case, *, tamper=False):
        messages = cli.blind.CASES[case][1]
        history = []
        cursor = None

        def predict(player, execute):
            nonlocal cursor
            index = len(history)
            history.append(player)

            def story(command, obj):
                result = execute(CLI + command + " - <<'JSON'\n" + json.dumps(obj, ensure_ascii=False) + '\nJSON')
                self.assertEqual(result['exit'], 0, command.split()[0])
                return json.loads(result['text'])

            ctx = story('query', query('Delta', since=cursor) if cursor is not None else query())
            cursor = unpack(ctx['data'])[0]['step']
            if case == 'ordinary' and index == 0:
                cursor = None
                return '安娜正在整理药草。'
            action = PREPARE if case == 'kitchen' else GIVE if case == 'give' and index == 1 else None
            body = turn(ctx['revision'], f'turn-{index}', '错误原文' if tamper else player,
                        '台面上多了一杯咖啡。' if case == 'kitchen' else '安娜抬头看了看。',
                        2 if case == 'kitchen' else 1, action=action)
            if case == 'kitchen':
                body['batch']['preview'] = True
                waiting = story('apply', body)
                self.assertEqual(story('resume', reply(waiting))['revision'], ctx['revision'])
                body['batch']['preview'] = False
            result = story('apply', body)
            if result['status'] == 'suspended':
                result = story('resume', reply(result))
            return '改写了' if tamper else rendered(result)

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
