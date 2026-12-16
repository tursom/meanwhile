"""Offline judge tests. The installed CLI gets fake config, no network and a fake fetch."""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import semantic_pi as pi


MODEL = 'judge-2.1'
SPEC = 'yym/' + MODEL
SYSTEM = 'Only extract.\nNo tools.'
USER = '  @file\n--model other\n/command\n\u2028\u2029  '
ANSWER = '  not JSON\u2028\u2029\n'


def stream(cwd, **overrides):
    prompt = dict(role='system', content='', sections=dict(preamble=SYSTEM, cwd=f'<cwd>\n{cwd}\n</cwd>'))
    request = dict(role='user', content=[dict(type='text', text=USER)])
    start = dict(role='assistant', provider='yym', model=MODEL, stopReason='pending', content=[])
    reply = dict(start, stopReason='stop', thinkingLevel='off', responseModel=MODEL, content=[
        dict(type='text', text=ANSWER[:5]), dict(type='thinking', thinking='private'),
        dict(type='text', text=ANSWER[5:])])
    reply.update(overrides)
    return [dict(type='session', cwd=str(cwd)), dict(type='agent_start'), dict(type='turn_start'),
            dict(type='message_start', message=prompt), dict(type='message_end', message=prompt),
            dict(type='message_start', message=request), dict(type='message_end', message=request),
            dict(type='message_start', message=start), dict(type='message_end', message=reply),
            dict(type='turn_end', message=reply, toolResults=[]),
            dict(type='agent_end', messages=[prompt, request, reply], willRetry=False),
            dict(type='agent_settled')]


def encode(events):
    return b''.join(json.dumps(event, ensure_ascii=False).encode() + b'\n' for event in events)


class ScriptedCLI(unittest.TestCase):
    def setUp(self):
        self.judge = pi.Judge(SPEC)
        self.enterContext(patch.object(os, 'environ', {'HOME': '/nonexistent'}))
        self.enterContext(patch.object(shutil, 'which', return_value='/mock/pi-coding-agent/dist/cli.js'))
        self.run = self.enterContext(patch.object(subprocess, 'run'))

    def test_identity_before_inference_and_raw_text(self):
        expected = dict(provider='yym', model=MODEL, response_model=MODEL, executor='pi-json',
                        decoding=dict(thinking='off'))
        self.assertEqual(json.loads(json.dumps(self.judge.identity)), expected)
        self.judge.identity['decoding']['thinking'] = 'high'
        self.run.assert_not_called()
        self.run.side_effect = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, encode(stream(kw['cwd'])))
        self.assertEqual(self.judge.extract(SYSTEM, USER), ANSWER)
        self.assertEqual(self.judge.identity, expected)
        self.run.assert_called_once()

    def test_astra_explicit_low(self):
        judge = pi.Judge('yym/gpt-6.3-astra')
        self.assertEqual(judge.identity['decoding']['thinking'], 'low')
        def reject(cmd, **kw):
            self.assertEqual(cmd[cmd.index('--thinking') + 1], 'low')
            self.assertEqual(kw['env']['JUDGE_THINKING'], 'low')
            return subprocess.CompletedProcess(cmd, 1, b'')
        self.run.side_effect = reject
        with self.assertRaises(ChildProcessError):
            judge.extract(SYSTEM, USER)
        self.run.assert_called_once()

    def test_no_implicit_provider_or_cli_patterns(self):
        for model in (None, '', MODEL, 'other/' + MODEL, 'yym/', 'yym/*', SPEC + ':low', SPEC + '\n',
                      'yym/--help', SPEC + ',other', 'yym/../file', 'yym/a b'):
            with self.subTest(model=model), self.assertRaises(ValueError):
                pi.Judge(model)
        for args in [('', USER), (SYSTEM, '\n'), (None, USER), (SYSTEM, {})]:
            with self.assertRaises(ValueError):
                self.judge.extract(*args)
        self.run.assert_not_called()

    def reject(self, output):
        self.run.reset_mock()
        self.run.side_effect = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, output(kw['cwd']))
        with self.assertRaises(ChildProcessError) as error:
            self.judge.extract(SYSTEM, USER)
        self.assertNotIn('private', str(error.exception))
        self.assertIsNone(error.exception.__context__)
        self.run.assert_called_once()

    def test_assistant_rejections(self):
        for change in (dict(provider='other'), dict(model='alias'), dict(responseModel='private'),
                       dict(responseModel=None), dict(responseModel=''), dict(thinkingLevel='low'),
                       dict(stopReason='length'), dict(stopReason='error', errorMessage='private'),
                       dict(stopReason='aborted'), dict(stopReason='toolUse'), dict(content=[]),
                       dict(content=[dict(type='text', text=' ')]), dict(content=[dict(type='image')]),
                       dict(content=[dict(type='text', text='ok'), dict(type='toolCall')])):
            with self.subTest(change=change):
                self.reject(lambda cwd: encode(stream(cwd, **change)))
        self.assertEqual(self.judge.identity['response_model'], MODEL)

    def test_injected_work_history_or_partial_events(self):
        for extra in (dict(type='auto_retry_start'), dict(type='compaction_start'), dict(type='turn_start'),
                      dict(type='tool_execution_start'), dict(type='extension_error', error='private'),
                      dict(type='message_update', assistantMessageEvent={'type': 'toolcall_start'})):
            self.reject(lambda cwd: encode(stream(cwd)[:8] + [extra] + stream(cwd)[8:]))
        for change in (lambda e: e[0].update(parentSession='old'),
                       lambda e: e[3]['message'].update(toolsAdded=[{'name': 'read'}]),
                       lambda e: e[3]['message']['sections'].update(project_context='private'),
                       lambda e: e[5]['message'].update(content='other user'),
                       lambda e: e[7]['message'].update(provider='other'),
                       lambda e: e[-3].update(toolResults=[{}]),
                       lambda e: e[-2].update(willRetry=True), lambda e: e.pop(),
                       lambda e: e.extend(e[:]), lambda e: e.insert(8, e[8])):
            def invalid(cwd):
                events = stream(cwd)
                change(events)
                return encode(events)
            self.reject(invalid)
        for suffix in (b'private\n', b'{"type":"error","type":"agent_settled"}\n', b'\xff\n', b''):
            self.reject(lambda cwd: encode(stream(cwd)[:-1]) + suffix)

    def test_process_failures_are_sanitized(self):
        for error in (OSError('private'), subprocess.TimeoutExpired(['private'], 1, output=b'private'),
                      subprocess.CompletedProcess(['private'], 1, b'private', b'private')):
            self.run.reset_mock()
            self.run.side_effect = [error]
            with self.assertRaises(ChildProcessError) as caught:
                self.judge.extract(SYSTEM, USER)
            self.assertNotIn('private', str(caught.exception))
            self.assertIsNone(caught.exception.__context__)
            self.run.assert_called_once()
            self.assertFalse(self.run.call_args.kwargs['cwd'].exists())


FETCH = r'''
import {appendFileSync} from 'node:fs';
async function fakeFetch(url, init) {
    appendFileSync(log, 'attempt\n');
    const {messages, input, tools, model} = JSON.parse(init.body);
    const turns = messages ?? input;
    if (process.permission.has('net') || process.permission.has('child') ||
        process.permission.has('fs.read', workspace) || process.permission.has('fs.write', workspace) ||
        model !== expected || tools?.length || turns.length !== 2 ||
        turns[0].role !== (input ? 'developer' : 'system') || turns[0].content !== system ||
        turns[1].role !== 'user' || turns[1].content.length !== 1 ||
        turns[1].content[0].text !== user) throw Error('bad request');
    if (mode === 'error') return new Response('private', {status: 503});
    const reported = mode === 'drift' ? 'different' : mode === 'unknown' ? undefined : model;
    if (input) {
        const item = {id:'msg_1', type:'message', role:'assistant', content:[{type:'output_text', text:answer}]};
        const events = [
            {type:'response.created', response:{id:'r', model: mode === 'unknown' ? undefined : model}},
            {type:'response.output_item.done', output_index:0, item},
            {type:'response.completed', response:{id:'r', model:reported, status:'completed', output:[item]}}
        ];
        const body = events.map(event => 'data: ' + JSON.stringify(event) + '\n\n').join('');
        return new Response(body, {headers:{'content-type':'text/event-stream'}});
    }
    const chunk = (delta, finish_reason = null) => 'data: ' + JSON.stringify({id:'mock',
        model: reported, object:'chat.completion.chunk',
        choices:[{index:0, delta, finish_reason}]}) + '\n\n';
    const tool_calls = [{index:0, id:'call', type:'function', function:{name:'bash', arguments:'{}'}}];
    const body = chunk({role:'assistant'}) + (mode === 'tool' ? chunk({tool_calls}, 'tool_calls') :
        chunk({content:answer}) + chunk({}, 'stop'));
    return new Response(body + 'data: [DONE]\n\n', {headers:{'content-type':'text/event-stream'}});
}
Object.defineProperty(globalThis, 'fetch', {get: () => fakeFetch, set: () => {}});
'''


@unittest.skipUnless(shutil.which('pi', path=pi._PATH), 'Pi CLI not installed')
class OfflineCLI(unittest.TestCase):
    def setUp(self):
        source = Path(self.enterContext(TemporaryDirectory(dir='/tmp')))
        provider = dict(api='openai-completions', baseUrl='https://offline.invalid/v1', apiKey='placeholder',
                        models=[dict(id=MODEL, name='Judge'),
                                dict(id='gpt-test', api='openai-responses', reasoning=True)])
        (source / 'models.json').write_text(json.dumps(dict(providers=dict(yym=provider))))
        (source / 'auth.json').write_text('{}')
        (source / 'AGENTS.md').write_text('not in the prompt')
        (source / 'APPEND_SYSTEM.md').write_text('also excluded')
        self.enterContext(patch.object(os, 'environ', dict(PI_CODING_AGENT_DIR=str(source),
                                                          STORY_TOKEN='private', NODE_OPTIONS='private')))
        self.attempts = []
        self.roots = []
        self.mode = 'success'
        self.run_cli = subprocess.run
        self.enterContext(patch.object(subprocess, 'run', side_effect=self.offline))

    def offline(self, command, *, env, cwd, **kwargs):
        self.assertEqual(command[:3], ['pi', '--mode', 'json'])
        for flag in ('--print', '--no-tools', '--no-extensions', '--no-context-files', '--offline',
                     '--no-session', '--no-skills', '--no-themes', '--no-prompt-templates', '--no-approve'):
            self.assertIn(flag, command)
        self.assertFalse(kwargs['shell'])
        self.assertIs(kwargs['stderr'], subprocess.DEVNULL)
        self.assertFalse(any(cwd.iterdir()))
        self.assertNotIn('private', str(env))
        root = cwd.parent
        self.roots.append(root)
        log = root / 'attempts'
        log.touch()
        variables = dict(log=str(log), workspace=str(Path(__file__).resolve()), expected=env['JUDGE_MODEL'],
                         system=SYSTEM, user=json.loads(kwargs['input']), answer=ANSWER, mode=self.mode)
        mock = 'const {' + ','.join(variables) + '}=' + json.dumps(variables) + ';\n' + FETCH
        options = env['NODE_OPTIONS'].split()
        self.assertIn('--permission', options)
        options.remove('--allow-net')
        options.append('--import=data:text/javascript;base64,' + base64.b64encode(mock.encode()).decode())
        env['NODE_OPTIONS'] = ' '.join(options)
        result = self.run_cli(command, cwd=cwd, env=env, **kwargs)
        self.attempts.append(log.read_text().count('attempt'))
        return result

    def test_real_cli_exact_wire_and_fresh_context(self):
        judge = pi.Judge(SPEC)
        for text in (USER, 'second'):
            self.assertEqual(judge.extract(SYSTEM, text), ANSWER)
        self.assertEqual(self.attempts, [1, 1])
        self.assertEqual(len(set(self.roots)), 2)
        self.assertFalse(any(root.exists() for root in self.roots))

    def test_no_fuzzy_match_or_second_request(self):
        for self.mode in ('fuzzy', 'error', 'tool', 'drift'):
            judge = pi.Judge('yym/judge' if self.mode == 'fuzzy' else SPEC)
            with self.subTest(mode=self.mode), self.assertRaises(ChildProcessError):
                judge.extract(SYSTEM, USER)
        self.assertEqual(self.attempts, [0, 1, 1, 1])
        self.assertFalse(any(root.exists() for root in self.roots))

    def test_responses_requires_reported_model_and_rejects_late_drift(self):
        judge = pi.Judge('yym/gpt-test')
        self.assertEqual(judge.extract(SYSTEM, USER), ANSWER)
        for self.mode in ('unknown', 'drift'):
            with self.subTest(mode=self.mode), self.assertRaises(ChildProcessError):
                judge.extract(SYSTEM, USER)
        self.assertEqual(self.attempts, [1, 1, 1])
