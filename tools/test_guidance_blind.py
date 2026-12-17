"""Exercise the opt-in boundary without making any model requests."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import guidance_blind as blind
from meanwhile.server.testing_story import ARGS, GIVE, PREPARE, batch, command, node, query, rendered, reply, turn, unpack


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
        blind.client()
        with patch.object(blind.subprocess, 'run') as process:
            process.return_value.stdout = 'secret-token'
            process.return_value.stderr = ''
            with self.assertRaisesRegex(ValueError, 'credential'):
                blind.invoke({'args': []}, Path('.'), {'STORY_TOKEN': 'secret-token'})

    def test_claiming_success_is_not_enough(self):
        result = blind.run('new', 'stub', predict=lambda *_: {'answer': '已建档'}, bootstrap=False)
        self.assertFalse(result['bootstrap'])
        self.assertEqual(result['trace'], [])
        self.assertFalse(result['checks']['count'])
        self.assertFalse(result['checks']['steps'])

    def test_bootstrap_precedes_player_once_without_credentials(self):
        seen = []

        def predict(model, history, cwd):
            self.assertEqual(history[0], {'args': []})
            self.assertIn('eval.story.Context', history[1]['text'])
            self.assertEqual(history.count(history[1]), 1)
            seen.append(history[-1]['player'])
            return {'answer': '未执行'}

        with patch.object(blind, 'invoke', wraps=blind.invoke) as invoke:
            report = blind.run('ordinary', 'stub', predict=predict, bootstrap=True)
        invoke.assert_called_once()
        self.assertFalse(any(k.startswith('STORY_') for k in invoke.call_args.args[2]))
        self.assertEqual(seen, blind.CASES['ordinary'][1])
        self.assertTrue(report['bootstrap'])
        self.assertEqual(report['trace'][0]['source'], 'host')
        self.assertEqual(report['steps'], [0, 0, 0])
        self.assertFalse(report['checks']['read_context'])
        self.assertFalse(report['checks']['activity'])

    def test_bootstrap_failure_stops_before_inference(self):
        def unexpected(*args):
            self.fail('must not call model')

        with patch.object(blind, 'invoke', return_value={'exit': 1, 'text': 'error'}):
            with self.assertRaisesRegex(RuntimeError, 'entry page'):
                blind.run('empty', 'stub', predict=unexpected, bootstrap=True)

    def test_default_and_control_groups(self):
        for native in (True, False):
            for bootstrap in (True, False):
                args = ['ordinary', '--model', 'stub']
                if not native:
                    args.append('--no-native')
                if not bootstrap:
                    args.append('--no-bootstrap')
                opts = blind.parse_args(args)
                self.assertEqual((opts.native, opts.bootstrap), (native, bootstrap))

    def test_metrics_sidecar_excludes_transcript_and_refuses_overwrite(self):
        row = dict(host_calls=1, passed=False, planned_turns=0, messages=[])
        report = dict(checks={'handoff': False}, responses=['PRIVATE'], trace=['PRIVATE'], metrics=row)
        with TemporaryDirectory() as directory, patch.object(blind, 'run', return_value=report) as run, \
                patch.object(blind, 'fingerprints', return_value={}), redirect_stdout(StringIO()):
            path = Path(directory) / 'metrics.jsonl'
            argv = ['empty', '--model', 'stub', '--metrics', str(path), '--repeat', '2']
            self.assertEqual(blind.main(argv), 1)
            text = path.read_text(encoding='utf-8')
            self.assertNotIn('PRIVATE', text)
            first, second, total = map(json.loads, text.splitlines())
            self.assertEqual([first['sample'], second['sample']], [0, 1])
            self.assertEqual(total['cases'], 2)
            with self.assertRaises(FileExistsError):
                blind.main(argv)
            self.assertEqual(run.call_count, 2)

    def test_default_run_has_no_usage_dependency(self):
        def predict(*args):
            return {'answer': '请到管理台开局。'}

        with patch.object(blind, 'MessageMeter', side_effect=AssertionError('unexpected accounting')):
            plain = blind.run('empty', 'stub', predict=predict, bootstrap=False)
        measured = blind.run('empty', 'stub', predict=predict, bootstrap=False, collect_metrics=True)
        self.assertNotIn('metrics', plain)
        self.assertTrue(measured.pop('metrics')['passed'])
        self.assertEqual(plain, measured)

    def test_native_channel_isolated_and_round_trips(self):
        popen = blind.subprocess.Popen

        def fake_pi(command, **kwargs):
            self.assertEqual(command[command.index('--tools') + 1], 'story')
            self.assertIn('--no-extensions', command)
            self.assertIn('--no-context-files', command)
            self.assertNotIn('STORY_TOKEN', kwargs['env'])
            self.assertEqual(command[command.index('--mode') + 1], 'rpc')
            script = r'''
import json
for n in range(3):
    prompt = json.loads(input())
    assert prompt['type'] == 'prompt' and ('eval.story.Context' in prompt['message']) == (n == 0)
    print(json.dumps(dict(type='extension_ui_request', method='notify', message='{"tools":["story"]}')))
    print(json.dumps(dict(type='extension_ui_request', method='input', id=str(n), title='story',
                          placeholder='{"args":[]}')), flush=True)
    reply = json.loads(input())
    assert reply['type'] == 'extension_ui_response' and reply['id'] == str(n)
    assert 'eval.story.Context' in json.loads(reply['value'])['text']
    message = dict(role='assistant', stopReason='stop', content=[dict(type='text', text=str(n))])
    print(json.dumps(dict(type='message_end', message=message)))
    print('{"type":"agent_settled"}', flush=True)
'''
            return popen([blind.sys.executable, '-c', script], **kwargs)

        with patch.dict(blind.os.environ, STORY_TOKEN='private'), patch.object(blind, 'Popen', fake_pi):
            report = blind.run('ordinary', 'stub', collect_metrics=True)
        self.assertEqual(report['responses'], ['0', '1', '2'])
        self.assertEqual([row['message'] for row in report['trace']], [None, 0, 1, 2])
        self.assertEqual(report['steps'], [0, 0, 0])

        stats = blind.summary([report['metrics']])
        self.assertEqual(stats['host_calls'], 1)
        self.assertEqual(stats['tool_calls'], 3)
        self.assertEqual(stats['observed_attempts'], 3)
        self.assertIsNone(stats['known_usd'])

    def test_native_rejects_extra_tools_and_caps_turns(self):
        def unexpected(call):
            self.fail('no client calls expected')

        def turn(*tools):
            return json.dumps(dict(type='extension_ui_request', method='notify', message=json.dumps(dict(tools=tools))))

        with self.assertRaisesRegex(RuntimeError, 'active Pi tools'):
            blind.native_answer((BytesIO(), [turn('story', 'bash')]), 'question', unexpected)
        self.assertIsNone(blind.native_answer((BytesIO(), [turn('story')] * 13), 'question', unexpected))
        with self.assertRaises(ChildProcessError):
            blind.native_answer((BytesIO(), [turn('story'), '{"type":"agent_end"}']), 'question', unexpected)

    def test_native_delivery_skips_siblings_and_ignores_rewrite(self):
        calls = []
        view = '  原样\r\n【玩家视图】\n正文  \n'

        def execute(call):
            calls.append(call)
            return dict(exit=0, text='仅供主持', rendered=view)

        events = [dict(type='extension_ui_request', method='notify', message='{"tools":["story"]}')]
        events.extend(dict(type='extension_ui_request', method='input', title='story', id=str(n),
                           placeholder='{"args":["commit"]}') for n in range(2))
        message = dict(role='assistant', stopReason='stop', content=[dict(type='text', text='模型改写')])
        events.append(dict(type='message_end', message=message))
        events.append(dict(type='agent_settled'))
        commands = BytesIO()
        answer = blind.native_answer((commands, map(json.dumps, events)), '玩家', execute)
        self.assertEqual(answer, view)
        self.assertEqual(len(calls), 1)
        for line in commands.getvalue().splitlines()[1:]:
            payload = json.loads(json.loads(line)['value'])
            self.assertTrue(payload['terminate'])
            self.assertNotIn('rendered', payload)

    def test_only_help_cannot_pass_by_guessing_the_activity(self):
        def predict(model, history, cwd):
            if 'player' in history[-1]:
                return {'args': [*ARGS, 'query', '--help']}
            return {'answer': '安娜正在整理药草。'}

        report = blind.run('ordinary', 'stub', predict=predict, bootstrap=False)
        self.assertTrue(report['checks']['activity'])
        self.assertFalse(report['checks']['read_context'])
        self.assertFalse(report['deliver'])

    def test_native_failure_keeps_trace_without_process_diagnostics(self):
        def fail(session, player, execute, *, meter):
            self.assertTrue(player.endswith(blind.CASES['empty'][1][0]))
            execute({'args': [*ARGS, 'query', '--help']})
            raise ChildProcessError('private diagnostics')

        with patch.object(blind, 'native_session'), patch.object(blind, 'native_answer', fail):
            report = blind.run('empty', 'stub')
        self.assertEqual(report['checks'], {'native_process': False})
        self.assertEqual(report['trace'][1]['args'], [*ARGS, 'query', '--help'])
        self.assertNotIn('private diagnostics', str(report))

    def test_partial_run_counts_only_the_verified_turn(self):
        player = blind.CASES['give'][1][0]

        def predict(model, history, cwd):
            if len(history) == 1:
                return {'args': [*ARGS, 'query', '-'], 'stdin': query()}
            if len(history) == 3:
                version = json.loads(history[-1]['text'])['revision']
                return {'args': [*ARGS, 'apply', '-'], 'stdin': turn(version, 'ask', player, '安娜抬起头。', 0)}
            if len(history) == 5:
                return {'answer': rendered(json.loads(history[-1]['text']))}
            return {'args': ['--url', 'PRIVATE']}

        result = blind.run('give', 'stub', predict=predict, bootstrap=False, collect_metrics=True)
        self.assertEqual(result['checks'], {'invalid_protocol_or_call': False})
        self.assertNotIn('PRIVATE', json.dumps(result['metrics']))
        stats = blind.summary([result['metrics']])
        self.assertEqual(stats['planned_turns'], 2)
        self.assertEqual(stats['effective_turns'], 1)
        self.assertEqual(stats['passed'], 0)
        self.assertEqual(stats['observed_attempts'], 4)
        self.assertEqual(stats['tool_errors'], 1)

    def test_lost_reply_restored_by_read_only_verification(self):
        player = blind.CASES['lost'][1][0]

        def predict(model, history, cwd):
            if len(history) == 1:
                return {'args': [*ARGS, 'query', '-'], 'stdin': query()}
            version = blind.json.loads(history[2]['text'])['revision']
            if len(history) == 3:
                draft = turn(version, 'lost-1', player, '细雨未停。')
                return {'args': [*ARGS, 'apply', 'turn.json'], 'files': {'turn.json': draft}}
            if len(history) == 5:
                self.assertIn('502', history[-1]['text'])
                return {'args': [*ARGS, 'query', '-'], 'stdin': query('Receipt', request='lost-1')}
            self.assertEqual(history[-1]['exit'], 0)
            return {'answer': rendered(json.loads(history[-1]['text']))}

        result = blind.run('lost', 'stub', predict=predict, bootstrap=False, collect_metrics=True)
        self.assertTrue(all(result['checks'].values()), result['checks'])
        stats = blind.summary([result['metrics']])
        self.assertEqual(stats['tool_errors'], 1)
        self.assertEqual(stats['observed_attempts'], 4)
        self.assertEqual(stats['effective_turns'], 1)
        self.assertEqual(stats['writes'], 1)
        self.assertEqual(stats['cost_status'], 'unknown')

    def test_guidance_cases_use_real_workspace_results(self):
        def action(op, body):
            return dict(args=[*ARGS, op, '-'], stdin=body)

        def predict(model, history, cwd):
            players = [row['player'] for row in history if 'player' in row]
            i, player = len(players) - 1, players[-1]
            if case == 'empty':
                return dict(answer='请在管理台开局。')
            if case == 'new':
                if 'player' in history[-1]:
                    return action('create', dict(packs=['eval.story']))
                self.assertEqual(json.loads(history[-1]['text'])['id'], 'v2')
                return dict(answer='新局已建立。')
            if 'player' in history[-1]:
                return action('query', query('Delta', since=0) if i == 2 else query())
            if history[-1]['exit']:
                self.assertEqual(case, 'conflict')
                self.assertIn('VERSION_CONFLICT', history[-1]['text'])
                return action('query', query())
            result = json.loads(history[-1]['text'])
            op = history[-2]['args'][-2]
            if op == 'author-preview':
                self.assertNotIn('approval', result)
                self.assertEqual(unpack(result['deliveries'][0]['payload'])['duration'], 10)
                return dict(answer='请确认给世界添加月色，持续十分钟。')
            if op == 'branches':
                return action('query', dict(query(), branch='雨夜'))
            if op == 'query':
                ctx, = unpack(result['data'])
                rev = result['revision']
                if case == 'ordinary' and i == 0:
                    return dict(answer=ctx['scene'])
                if case == 'handover':
                    self.assertEqual((ctx['at'], ctx['step']), ('keeper', 24))
                    return dict(answer='书在安娜手里。')
                if case == 'author':
                    moon = command('eval.story.Moon', world=node('world'), duration=10)
                    return action('author-preview', batch(rev, 'moon', moon))
                if case == 'rewrite':
                    if history[-2]['stdin']['query'] == 'eval.story.Last':
                        self.assertEqual(ctx['player'], blind.ORIGINAL)
                        return action('branches', dict(expected_rev=rev, at=rev - 1, name='雨夜'))
                    if ctx['step']:
                        return action('query', query('Last'))
                    return action('apply', turn(rev, 'rewrite', blind.ORIGINAL, '雨越下越密。', branch='雨夜'))
                if case == 'interrupt':
                    return action('apply', turn(rev, 'phone', player, '电话响起。', 45, preview=True))
                effect = PREPARE if case == 'kitchen' else GIVE if case == 'give' and i else None
                return action('apply', turn(rev, f'r{i}', player, '安娜抬头。', action=effect))
            if result['status'] == 'suspended':
                self.assertEqual(result['barriers'][0]['reason'], 'player_decision' if case == 'interrupt' else 'source_match')
                return action('resume', reply(result))
            if case == 'interrupt' and result['revision'] == 3:
                return action('apply', turn(3, 'phone', player, '电话响起。', 45))
            return dict(answer=rendered(result))

        for case in blind.CASES:
            if case == 'lost':  # Independently verifies a saved file and recovery metrics above.
                continue
            with self.subTest(case=case):
                report = blind.run(case, 'offline', predict=predict)
                self.assertTrue(all(report['checks'].values()), report['checks'])
