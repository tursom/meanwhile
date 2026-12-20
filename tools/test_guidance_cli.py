"""Offline tests: mock the model, use only an isolated loopback game server."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import guidance_cli as cli
from meanwhile.server.testing_cli import parse
from meanwhile.server.testing_story import (GIVE, MAIN, PREPARE, client, deliveries, draft_commands, node, query_args,
                                            rendered, reply_args, snapshot, story_fixture, turn, unpack)


MODEL = 'venice/glm-5-3-flash-uncensored'
CLI = 'client/mw --workspace v2 --json '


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
        for command, code in [('env', 'DENIED_NON_CLI'), ('client/mw private-command', 'DENIED_CLI_ARGS'),
                              ('client/mw look && env', 'DENIED_COMMAND_CHAIN'),
                              ('client/mw draft new; client/mw commit', 'DENIED_COMMAND_CHAIN'),
                              ('client/mw draft add private\ntext', 'DENIED_UNQUOTED_MULTILINE'),
                              ('client/mw draft text 「private」', 'DENIED_UNQUOTED_MULTILINE'),
                              ('client/mw draft show > private', 'DENIED_BAD_REDIRECT'),
                              ('client/mw draft add < private', 'DENIED_BAD_REDIRECT'),
                              ('client/mw draft add `private`', 'DENIED_SHELL_SUBSTITUTION'),
                              ('client/mw draft add $(private)', 'DENIED_SHELL_SUBSTITUTION'),
                              ('client/mw draft add <<EOF\nprivate', 'DENIED_INPUT'),
                              (CLI + 'query eval.story.Context world=@private.json', 'DENIED_FILE')]:
            self.assertEqual(self.call(command)['exit'], 126)
            self.assertEqual(runner.events[-1]['data'], {'error_code': code})
        self.assertNotIn('private', str(runner.events))
        self.assertFalse(self.service.take_calls())

    def test_literal_heredoc_punctuation_is_data(self):
        text = json.dumps({'t': 'str', 'v': '「原文; && >」'}, ensure_ascii=False)
        new, add, preview = draft_commands('text', '@-', '回应')
        self.assertEqual(self.call(CLI + shlex.join(new))['exit'], 0)
        cmd = CLI + shlex.join(add) + " <<'END'\n" + text + '\nEND'
        self.assertEqual(parse(cmd)[1], text + '\n')
        self.assertEqual(self.call(cmd)['exit'], 0)
        self.assertEqual(self.call(CLI + shlex.join(preview))['exit'], 0)
        self.assertEqual(snapshot(self.service)['step'], 0)
        self.assertEqual(self.call(CLI + 'commit')['exit'], 0)
        self.assertEqual(snapshot(self.service)['last']['player'], '「原文; && >」')

    def test_no_ambient_environment_or_path_control(self):
        blocked = [
            'env', 'bash -c id', 'cat AGENTS.md', 'cat /etc/passwd', 'echo $MW_TOKEN',
            'client/mw; id', 'client/mw && id', 'client/mw\nid', 'client/mw | head',
            'client/mw `id`', 'client/mw $(id)', 'client/mw < file', 'client/mw > /tmp/out',
            'client/mw --url=https://example.org list', 'client/mw -url=x list',
            'client/mw --workspace other look', CLI + '--branch side look',
            CLI + 'act eval.story.Moon world=world duration=10', CLI + 'co"mmit" --confirm',
            CLI + 'draft add eval.story.Moon world=world duration=10', CLI + 'evolve apply --confirm',
            'client/mw me', 'client/mw --json -url=x list', CLI + '--session other look',
            CLI + 'reply --url true', CLI + 'reply --workspace=other', CLI + 'reply x @/proc/self/environ',
            'client/mw draft add <<< $HOME', 'client/mw draft new <<EOF\nx\nEOF\nid',
            'client/mw draft add <<EOF\nx\nEOF\nid\nEOF', 'client/mw draft add <<EOF\n`id`\nEOF',
            'cat > ../f.json <<EOF\n{}\nEOF', 'echo [] > f.json', 'echo {} > .env',
            CLI + 'draft add eval.story.Turn player=@../draft.json', CLI + 'query eval.story.Context world=@story.json',
            CLI + 'draft add eval.story.Turn player=@/proc/self/environ', CLI + 'draft add eval.story.Turn --url=x',
            CLI + 'commit', CLI + 'create v2 --pack eval.story', CLI + 'branches', CLI + 'query --file secret',
            CLI + '--workspace elsewhere look', CLI + '--branch other draft preview',
            CLI + 'query eval.story.Context world=@../test.json', CLI + 'query eval.story.Context world=@unknown.json',
            CLI + 'query eval.story.Context world=world --branch=other', CLI + 'query eval.story.Context token=x',
            CLI + 'query eval.story.Context world=world --url=https://example.org', CLI + 'query eval.story.Context --session=x',
            'client/mw look\x00', 'client/mw ' + 'x' * 65536,
        ]
        (self.executor.cwd / 'story.json').write_text('{}')
        for command in blocked:
            with self.subTest(command=command[:80]):
                self.assertEqual(self.call(command)['exit'], 126)
                self.assertEqual(self.executor.trace[-1]['error_code'], 'DENIED')
        self.assertFalse(self.service.take_calls())
        self.assertNotIn('MW_TOKEN', str(self.executor.trace))
        self.assertNotIn('unknown.json', str(self.executor.trace))

    def test_workspace_and_raw_stdin(self):
        text = json.dumps(node('world'))
        query = 'query eval.story.Context world=@-'
        for command, data in [
            ('client/mw', ''), (CLI + 'look', ''), (CLI + 'act eval.story.Turn --info', ''),
            (f"printf '%s' '{text}' | {CLI}{query}", text),
            (f"{CLI}{query} <<'EOF'\n{text}\nEOF", text + '\n'),
            (f"{CLI}--branch main {query} <<< '{text}'", text + '\n'),
            (f"echo -n '{text}' | {CLI}{query}", text),
        ]:
            with self.subTest(command=command), patch.dict(os.environ, MW_MANAGE_TOKEN='bad', HTTPS_PROXY='bad'):
                self.assertEqual(self.call(command)['exit'], 0)
                self.assertEqual(parse(command)[1], data)
                self.assertEqual(self.executor.env, dict(HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / 'config'),
                                  MW_URL=self.service.url, MW_TOKEN=self.service.tokens['game']))
        self.assertNotIn(text, str(self.executor.trace))
        self.assertNotIn('traveler_gear_0', str(self.executor.trace))

    def test_only_the_current_matching_draft_can_be_submitted(self):
        new, give, add, check = draft_commands('req', '原文', '正文', action=GIVE)
        wrong = [a if a != 'request=req' else 'request=other' for a in add]
        for steps in ([new, give], [new, wrong], [new, add, add], [new, add, give], [new, add, ['draft', 'discard']]):
            for args in steps:
                self.assertEqual(self.call(CLI + shlex.join(args))['exit'], 0)
            self.assertEqual(self.call(CLI + shlex.join(check))['exit'], 126)
            self.assertEqual(self.call(CLI + 'commit')['exit'], 126)
        self.assertFalse(self.service.take_calls())
        self.assertEqual(self.service.heads(), {'main': self.rev})

    def test_json_is_private_reusable_and_not_a_filesystem(self):
        name = 'private.json'
        path = self.executor.cwd / name
        cmd = CLI + 'query eval.story.Context world=@' + name
        self.assertEqual(self.call(f'cat <<JSON > {name}\n{json.dumps(node("world"))}\nJSON')['exit'], 0)
        self.assertFalse(self.service.take_calls())
        for _ in range(2):
            self.assertEqual(self.call(cmd)['exit'], 0)
            self.assertFalse(path.exists())
        path.symlink_to(self.root / 'outside')
        self.assertNotEqual(self.call(cmd)['exit'], 0)
        self.assertFalse((self.root / 'outside').exists())
        self.assertEqual(len(self.service.take_calls()), 2)
        self.assertNotIn(name, str(self.executor.trace))
        self.assertNotIn('eval.story.Context', str(self.executor.trace))

    def test_output_and_diagnostics(self):
        self.executor.secrets += ('已配置',)
        self.assertNotIn('已配置', str(self.call('client/mw')))
        self.assertEqual(self.executor.trace[-1]['error_code'], 'FILTERED')
        for args in draft_commands('private-detail', 'p', 'n'):
            self.assertEqual(self.call(CLI + shlex.join(args))['exit'], 0)
        self.service.call(MAIN + '/apply', turn(self.rev, 'other', 'p', 'n'), 'session')
        self.assertEqual(self.call(CLI + 'commit')['exit'], 1)
        self.assertEqual(self.executor.trace[-1]['error_code'], 'VERSION_CONFLICT')
        self.assertEqual(self.executor.execute(0, 'client/mw', timeout=1e-9)['exit'], 124)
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
        assert.equal(process.env.MW_TOKEN, undefined);
        assert.equal(process.env.PATH, undefined);
        assert.equal(systemPrompt, '你是游戏主持人，先用 bash 无参数运行 client/mw 阅读入口，按返回的 CLI 引导完成玩家请求，把决定留给玩家。');
        assert.deepEqual(tools.map(t => t.name), ['bash']);
        if (n++ === 0) {
            assert.equal(messages.length, 1);
            assert.equal(messages[0].content, '玩家原文');
            return {role:'assistant', stopReason:'toolUse', content:[
                {type:'toolCall', name:'bash', arguments:{command:'client/mw'}, id:'a'}]};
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
                patch.dict(os.environ, MW_TOKEN='private'), \
                cli.model_session(MODEL, offline=True) as answer:
            calls = []

            def execute(command):
                calls.append(command)
                return dict(text='CLI输出', exit=0)

            self.assertEqual(answer('玩家原文', execute), '模型回答')
            self.assertEqual(answer('第二条', execute), '模型回答')
            self.assertEqual(calls, ['client/mw'])

    def test_cannot_claim_success_or_fake_context(self):
        def predict(player, execute):
            execute('client/mw --url=private list')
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

            def run(*args):
                return json.loads(call(CLI + shlex.join(args)))

            self.assertIn('std.building.Prepare', call('client/mw'))
            rev = run(*query_args())['revision']
            call('cat > player.json <<JSON\n' + json.dumps(dict(t='str', v=player)) + '\nJSON')
            for args in draft_commands('kitchen', '@player.json', '台面上多了一杯咖啡。', 2, action=PREPARE):
                first = run(*args)
            self.assertEqual(first['barriers'][0]['reason'], 'source_match')
            preview = run(*reply_args(first))
            self.assertEqual(preview['revision'], rev)
            self.assertEqual(deliveries(preview, 'building.process')[0]['product'], 'drink')
            receipt = run(*reply_args(run('commit')))
            self.assertEqual(rendered(run(*query_args('Receipt', request='kitchen'))), rendered(receipt))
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

            def story(*args):
                result = execute(CLI + shlex.join(args))
                self.assertEqual(result['exit'], 0, args[0])
                return json.loads(result['text'])

            ctx = story(*query_args('Delta', since=cursor)) if cursor is not None else story(*query_args())
            cursor = unpack(ctx['data'])[0]['step']
            if case == 'ordinary' and index == 0:
                cursor = None
                return '安娜正在整理药草。'
            action = PREPARE if case == 'kitchen' else GIVE if case == 'give' and index == 1 else None
            for args in draft_commands(f'turn-{index}', '错误原文' if tamper else player,
                                       '台面上多了一杯咖啡。' if case == 'kitchen' else '安娜抬头看了看。',
                                       2 if case == 'kitchen' else 1, action=action):
                preview = story(*args)
            if preview['status'] == 'suspended':
                preview = story(*reply_args(preview))
            self.assertEqual(preview['revision'], ctx['revision'])
            result = story('commit')
            if result['status'] == 'suspended':
                result = story(*reply_args(result))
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
