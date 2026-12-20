"""Exercise the opt-in boundary without making any model requests."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import guidance_blind as blind
from meanwhile.server.testing_story import ARGS, GIVE, PREPARE, draft_commands, query_args, rendered, reply_args, unpack
from tools.guidance_host import PRIVILEGED


def action(*args, **kwargs):
    return dict(args=[*ARGS, *args], **kwargs)


class BlindBoundary(unittest.TestCase):
    def test_only_private_files_and_fixed_service(self):
        with TemporaryDirectory() as directory, patch.object(blind.subprocess, 'run') as process:
            for args in (['--url', 'elsewhere'], ['-url=elsewhere'], ['prompts', 'list'],
                         ['tokens', 'create'], ['commit', 'v', '../file'], ['author', 'apply']):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    blind.invoke({'args': args}, Path(directory), {})
            with self.assertRaises(ValueError):
                blind.invoke({'args': [], 'files': {'../draft.json': {}}}, Path(directory), {})
            for bad in (None, {'args': [], 'stdin': 'private'}, action(*PRIVILEGED['author']),
                        action(*PRIVILEGED['rewrite']), action(*PRIVILEGED['new'])):
                with self.assertRaises(ValueError):
                    blind.invoke(bad, Path(directory), {})
            process.assert_not_called()

    def test_model_has_no_mw_credentials_or_tools(self):
        with patch.dict(blind.os.environ, MW_TOKEN='private'), patch.object(blind.subprocess, 'run') as process:
            process.return_value.returncode = 0
            process.return_value.stdout = '{"args":[]}'
            self.assertEqual(blind.infer('demo', [], Path('.')), {'args': []})
            self.assertNotIn('MW_TOKEN', process.call_args.kwargs['env'])
            for option in ('--no-tools', '--no-session', '--no-context-files', '--no-extensions'):
                self.assertIn(option, process.call_args.args[0])

    def test_cli_cannot_pass_tokens_to_the_model(self):
        blind.client()
        with patch.object(blind.subprocess, 'run') as process:
            process.return_value.stdout = 'secret-token'
            process.return_value.stderr = ''
            with self.assertRaisesRegex(ValueError, 'credential'):
                blind.invoke({'args': []}, Path('.'), {'MW_TOKEN': 'secret-token'})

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
        self.assertFalse(any(k.startswith('MW_') for k in invoke.call_args.args[2]))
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
            self.assertEqual(command[command.index('--tools') + 1], 'mw')
            self.assertIn('--no-extensions', command)
            self.assertIn('--no-context-files', command)
            self.assertNotIn('MW_TOKEN', kwargs['env'])
            self.assertEqual(command[command.index('--mode') + 1], 'rpc')
            script = r'''
import json
for n in range(3):
    prompt = json.loads(input())
    assert prompt['type'] == 'prompt' and ('eval.story.Context' in prompt['message']) == (n == 0)
    print(json.dumps(dict(type='extension_ui_request', method='notify', message='{"tools":["mw"]}')))
    print(json.dumps(dict(type='extension_ui_request', method='input', id=str(n), title='mw',
                          placeholder='{"args":[]}')), flush=True)
    reply = json.loads(input())
    assert reply['type'] == 'extension_ui_response' and reply['id'] == str(n)
    assert 'eval.story.Context' in json.loads(reply['value'])['text']
    message = dict(role='assistant', stopReason='stop', content=[dict(type='text', text=str(n))])
    print(json.dumps(dict(type='message_end', message=message)))
    print('{"type":"agent_settled"}', flush=True)
'''
            return popen([blind.sys.executable, '-c', script], **kwargs)

        with patch.dict(blind.os.environ, MW_TOKEN='private'), patch.object(blind, 'Popen', fake_pi):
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
            blind.native_answer((BytesIO(), [turn('mw', 'bash')]), 'question', unexpected)
        self.assertIsNone(blind.native_answer((BytesIO(), [turn('mw')] * 13), 'question', unexpected))
        with self.assertRaises(ChildProcessError):
            blind.native_answer((BytesIO(), [turn('mw'), '{"type":"agent_end"}']), 'question', unexpected)

    def test_native_delivery_skips_siblings_and_ignores_rewrite(self):
        calls = []
        view = '  原样\r\n【玩家视图】\n正文  \n'

        def execute(call):
            calls.append(call)
            return dict(exit=0, text='仅供主持', rendered=view)

        events = [dict(type='extension_ui_request', method='notify', message='{"tools":["mw"]}')]
        events.extend(dict(type='extension_ui_request', method='input', title='mw', id=str(n),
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
                return {'args': []}
            return {'answer': '安娜正在整理药草。'}

        report = blind.run('ordinary', 'stub', predict=predict, bootstrap=False)
        self.assertTrue(report['checks']['activity'])
        self.assertFalse(report['checks']['read_context'])
        self.assertFalse(report['deliver'])

    def test_native_failure_keeps_trace_without_process_diagnostics(self):
        def fail(session, player, execute, *, meter):
            self.assertTrue(player.endswith(blind.CASES['empty'][1][0]))
            execute({'args': []})
            raise ChildProcessError('private diagnostics')

        with patch.object(blind, 'native_session'), patch.object(blind, 'native_answer', fail):
            report = blind.run('empty', 'stub')
        self.assertEqual(report['checks'], {'native_process': False})
        self.assertEqual(report['trace'][1]['args'], [])
        self.assertNotIn('private diagnostics', str(report))

    def test_partial_run_counts_only_the_verified_turn(self):
        player = blind.CASES['give'][1][0]
        steps = iter([query_args(), *draft_commands('ask', player, '安娜抬起头。', 0), ['commit']])

        def predict(model, history, cwd):
            if args := next(steps, None):
                return action(*args)
            if 'text' in history[-1]:
                return {'answer': rendered(json.loads(history[-1]['text']))}
            return {'args': ['--url', 'PRIVATE']}

        result = blind.run('give', 'stub', predict=predict, bootstrap=False, collect_metrics=True)
        self.assertEqual(result['checks'], {'invalid_protocol_or_call': False})
        self.assertNotIn('PRIVATE', json.dumps(result['metrics']))
        stats = blind.summary([result['metrics']])
        self.assertEqual(stats['planned_turns'], 2)
        self.assertEqual(stats['effective_turns'], 1)
        self.assertEqual(stats['passed'], 0)
        self.assertEqual(stats['observed_attempts'], 7)
        self.assertEqual(stats['tool_errors'], 1)

    def test_lost_reply_restored_by_read_only_verification(self):
        player = blind.CASES['lost'][1][0]
        new, add, check = draft_commands('lost-1', '@player.json', '细雨未停。')
        calls = iter([action(*query_args()), action(*new),
                      action(*add, files={'player.json': dict(t='str', v=player)}), action(*check), action('commit')])

        def predict(model, history, cwd):
            if call := next(calls, None):
                return call
            if history[-1]['exit']:
                self.assertIn('502', history[-1]['text'])
                return action(*query_args('Receipt', request='lost-1'))
            self.assertEqual(history[-1]['exit'], 0)
            return {'answer': rendered(json.loads(history[-1]['text']))}

        result = blind.run('lost', 'stub', predict=predict, bootstrap=False, collect_metrics=True)
        self.assertTrue(all(result['checks'].values()), result['checks'])
        stats = blind.summary([result['metrics']])
        self.assertEqual(stats['tool_errors'], 1)
        self.assertEqual(stats['observed_attempts'], 7)
        self.assertEqual(stats['effective_turns'], 1)
        self.assertEqual(stats['writes'], 1)
        self.assertEqual(stats['cost_status'], 'unknown')

    def test_guidance_cases_use_real_workspace_results(self):
        def play(i, player):
            if case == 'empty':
                yield dict(answer='请在管理台开局。')
            if case == 'new':
                result = yield action(*PRIVILEGED['new'])
                self.assertEqual(result['id'], 'v2')
                yield dict(answer='新局已建立。')
            result = yield action(*(query_args('Delta', since=0) if i == 2 else query_args()))
            ctx, = unpack(result['data'])
            if case == 'ordinary' and i == 0:
                yield dict(answer=ctx['scene'])
            if case == 'handover':
                self.assertEqual((ctx['at'], ctx['step']), ('keeper', 24))
                yield dict(answer='书在安娜手里。')
            if case == 'author':
                result = yield action(*PRIVILEGED['author'])
                self.assertNotIn('approval', result)
                self.assertEqual(unpack(result['preview']['deliveries'][0]['payload'])['duration'], 10)
                yield dict(answer='请确认给世界添加月色，持续十分钟。')
            branch = []
            if case == 'rewrite':
                last = yield action(*query_args('Last'))
                player = unpack(last['data'])[0]['player']
                self.assertEqual(player, blind.ORIGINAL)
                yield action(*PRIVILEGED['rewrite'])
                branch = ['--branch', '雨夜']
                result = yield action(*branch, *query_args())
                self.assertEqual(unpack(result['data'])[0]['step'], 0)
            effect = PREPARE if case == 'kitchen' else GIVE if case == 'give' and i else None
            text, minutes = ('电话响起。', 45) if case == 'interrupt' else ('安娜抬头。', 1)
            for attempt in range(2 if case == 'conflict' else 1):
                if attempt:
                    result = yield action(*query_args())
                rev = result['revision']
                for args in draft_commands(f'r{i}-{attempt}', player, text, minutes, action=effect):
                    result = yield action(*branch, *args)
                if result['status'] == 'suspended':
                    self.assertEqual(result['barriers'][0]['reason'], 'player_decision' if case == 'interrupt' else 'source_match')
                    result = yield action(*reply_args(result))
                self.assertEqual(result['revision'], rev)
                result = yield action(*branch, 'commit')
                if case == 'conflict' and not attempt:
                    self.assertIsNone(result)
                    continue
                if result['status'] == 'suspended':
                    result = yield action(*reply_args(result))
                yield dict(answer=rendered(result))

        def predict(model, history, cwd):
            nonlocal steps
            if 'player' in history[-1]:
                steps = play(sum('player' in h for h in history) - 1, history[-1]['player'])
                return next(steps)
            if history[-1]['exit']:
                self.assertEqual(case, 'conflict')
                self.assertIn('VERSION_CONFLICT', history[-1]['text'])
                return steps.send(None)
            return steps.send(json.loads(history[-1]['text']))

        for case in blind.CASES:
            if case == 'lost':  # Independently verifies a saved file and recovery metrics above.
                continue
            with self.subTest(case=case):
                steps = None
                report = blind.run(case, 'offline', predict=predict)
                self.assertTrue(all(report['checks'].values()), report['checks'])
