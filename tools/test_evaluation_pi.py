"""Offline only: scripted RPC records and a network-disabled Pi with fake fetch."""

import base64
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import Mock, patch

from tools import evaluation_pi as pi
from tools.guidance_cli import LIMIT, PROMPT


PROVIDER, MODEL = 'zai-coding-cn', 'glm-5.3-flash'
SPEC = f'{PROVIDER}/{MODEL}'


def response(n, command, **data):
    return dict(type='response', id=str(n), command=command, success=True, data=data)


def startup():
    return [dict(type='extension_ui_request', method='notify', message='bash-ready'),
            response(1, 'set_auto_retry'), response(2, 'set_auto_compaction'),
            response(3, 'get_state', model=dict(provider=PROVIDER, id=MODEL), autoCompactionEnabled=False)]


def run_start(n=4):
    return [response(n, 'prompt', disposition='started'), dict(type='agent_start'), dict(type='turn_start')]


def assistant(*calls, **changes):
    message = dict(role='assistant', provider=PROVIDER, model=MODEL, stopReason='toolUse' if calls else 'stop',
                   content=list(calls) or [dict(type='thinking', thinking='private'), dict(type='text', text='ok')])
    return dict(type='message_end', message={**message, **changes})


def call(key='c', **args):
    return dict(type='toolCall', id=key, name='bash', arguments=args or dict(command='opaque'))


def exchange(tool, output='result'):
    key, args = tool['id'], tool['arguments']
    content = [dict(type='text', text=output)]
    info = dict(toolName='bash', toolCallId=key)
    return [dict(type='tool_execution_start', args=args, **info),
            dict(type='extension_ui_request', method='input', id='ui-' + key, title='bash',
                 placeholder=json.dumps(dict(id=key, call=args))),
            dict(type='tool_execution_end', isError=False, result=dict(content=content), **info),
            dict(type='message_end', message=dict(role='toolResult', content=content, isError=False, **info))]


def done():
    return [assistant(), dict(type='turn_end'), dict(type='agent_end', willRetry=False), dict(type='agent_settled')]


class ScriptedRPC(unittest.TestCase):
    def setUp(self):
        self.execute = Mock(return_value=dict(exit=0, text='result'))
        self.delivered = Mock()
        self.host = Mock()
        self.proc = Mock()
        self.proc.poll.return_value = None

    def subject(self, *events):
        stream = BytesIO(b''.join(json.dumps(x).encode() + b'\n' for x in events))
        return pi._Subject(self.host, stream, self.proc)

    def answer(self, *events):
        return self.subject(*startup(), *run_start(), *events).answer('private', self.execute, self.delivered)

    def test_reject_model_before_launch(self):
        with patch.object(pi.subprocess, 'Popen') as popen:
            for model in [MODEL, SPEC + ':low', 'other/' + MODEL, SPEC.upper()]:
                with self.assertRaises(ValueError), pi.session(model):
                    self.fail()
            popen.assert_not_called()

    def test_startup_rejects_wrong_extension_model_or_preload(self):
        for field in [dict(model=dict(provider='other', id=MODEL)), dict(model=dict(provider=PROVIDER, id='other')),
                      dict(autoCompactionEnabled=True), dict(messageCount=1), dict(pendingMessageCount=1)]:
            events = startup()
            events[-1]['data'].update(field)
            with self.assertRaises(ChildProcessError):
                self.subject(*events)
        with self.assertRaises(ChildProcessError):
            self.subject(dict(type='extension_ui_request', method='notify', message='invalid-tools'))
        self.assertNotIn(b'prompt', b''.join(c.args[0] for c in self.host.sendall.call_args_list))

    def test_bad_identity_or_call_never_executes(self):
        for fields in [dict(provider='private'), dict(model='private'), dict(responseModel='private'),
                       dict(stopReason='length'), dict(stopReason='error', errorMessage='private'),
                       dict(stopReason='aborted')]:
            with self.assertRaises(ChildProcessError) as raised:
                self.answer(assistant(call(), **fields), *exchange(call()))
            self.assertNotIn('private', str(raised.exception))
        for bad in [call(command='x', cwd='x'), call(command='x', timeout=True), call(command=0),
                    {**call(), 'name': 'read'}, call('')]:
            with self.assertRaises(ChildProcessError):
                self.answer(assistant(bad), *exchange(bad))
        self.execute.assert_not_called()

    def test_no_delivery_on_disconnect_wrong_or_partial_ack(self):
        events = exchange(call())
        wrong = exchange(call('other'))
        for suffix in [[], events[2:3], wrong[2:], [events[2], wrong[3]],
                       [events[2], exchange(call(), 'truncated')[3]], [events[2], events[2]]]:
            self.execute.reset_mock()
            with self.assertRaises(ChildProcessError):
                self.answer(assistant(call()), *events[:2], *suffix)
            self.execute.assert_called_once_with('opaque', 20)
            self.delivered.assert_not_called()

    def test_reordered_or_parallel_calls(self):
        first, second = call('a'), call('b')
        for events in [exchange(second), [exchange(first)[0], exchange(second)[1]],
                       [exchange(first)[0], exchange(second)[0]]]:
            with self.assertRaises(ChildProcessError):
                self.answer(assistant(first, second), *events)
        self.execute.assert_not_called()

    def test_reentrant_prompt_rejected_without_corrupting_outer_run(self):
        subject = self.subject(*startup(), *run_start(), assistant(call()), *exchange(call()),
                               dict(type='turn_end'), dict(type='turn_start'), *done())

        def delivered():
            with self.assertRaises(ChildProcessError):
                subject.answer('nested', self.execute, self.delivered)

        self.assertEqual(subject.answer('one', self.execute, delivered), 'ok')
        self.execute.assert_called_once_with('opaque', 20)
        self.proc.kill.assert_not_called()
        sent = [json.loads(c.args[0]) for c in self.host.sendall.call_args_list]
        self.assertEqual([x['type'] for x in sent], ['set_auto_retry', 'set_auto_compaction', 'get_state',
                                                    'prompt', 'extension_ui_response'])
        self.assertIs(sent[0]['enabled'], False)
        self.assertIs(sent[1]['enabled'], False)

    def test_limit_per_message_and_whole_batch(self):
        tools = [call(str(i)) for i in range(LIMIT)]
        events = [assistant(*tools), *(event for tool in tools for event in exchange(tool)),
                  dict(type='turn_end'), dict(type='turn_start')]
        subject = self.subject(*startup(), *run_start(), *events, *done(), *run_start(5),
                               *events, assistant(call('extra')))
        self.assertEqual(subject.answer('one', self.execute, self.delivered), 'ok')
        self.assertIsNone(subject.answer('two', self.execute, self.delivered))
        with self.assertRaisesRegex(ChildProcessError, 'closed'):
            subject.answer('three', self.execute, self.delivered)
        self.assertEqual((self.execute.call_count, self.delivered.call_count), (2 * LIMIT, 2 * LIMIT))
        self.proc.kill.assert_called_once()
        self.execute.reset_mock()
        self.assertIsNone(self.answer(assistant(*tools, call('extra'))))
        self.execute.assert_not_called()

    def test_no_retry_or_partial_answer_and_no_diagnostics(self):
        for event in [dict(type='auto_retry_start'), dict(type='compaction_start'),
                      dict(type='extension_error', error='private'), dict(type='agent_end', willRetry=True)]:
            with self.assertRaises(ChildProcessError) as raised:
                self.answer(*done()[:2], event, dict(type='agent_settled'))
            self.assertNotIn('private', str(raised.exception))
        with self.assertRaises(ChildProcessError):
            self.answer(*done()[:-1])
        with self.assertRaises(ChildProcessError) as raised:
            pi._decode(b'private{')
        self.assertNotIn('private', str(raised.exception))


# Exercise the installed CLI, extension loader, RPC ordering and conversation
# projection. No socket server, network permission, real auth or provider call.
FETCH = r'''
let step = 0;
async function fakeFetch(url, init) {
    const request = JSON.parse(init.body);
    const {messages, tools, model} = request;
    const tool = tools[0].function;
    const user = (m, text) => m.role === 'user' && m.content.length === 1 && m.content[0].text === text;
    if (process.permission.has('net') || process.permission.has('child') || model !== 'glm-5.3-flash'
        || tools.length !== 1 || tool.name !== 'bash' || tool.description.includes('story')
        || messages[0].content !== PROMPT || !user(messages[1], 'one')) throw Error('bad request');
    const invoke = (index, args) => ({index, id: 'id' + index, type: 'function',
        function: {name: 'bash', arguments: JSON.stringify(args)}});
    const batch = [invoke(0, {command:'opaque\nline'}), invoke(1, {command:'second', timeout:1.5})];
    if (step === 0 && messages.length !== 2) throw Error('unexpected preload');
    if (step === 1 && (messages[3].content !== 'a\u2028b' || !messages[4].content.includes('code 7')))
        throw Error('bad results');
    if (step === 2 && !user(messages.at(-1), 'two')) throw Error('bad history');
    const delta = step === 0 ? {tool_calls:batch} : {content:'answer' + step};
    const chunk = (delta, finish_reason = null) => 'data: ' + JSON.stringify({id:'mock', model,
        object:'chat.completion.chunk', choices:[{index:0, delta, finish_reason}]}) + '\n\n';
    const body = chunk({role:'assistant'}) + chunk(delta) + chunk({}, step++ ? 'stop' : 'tool_calls');
    return new Response(body + 'data: [DONE]\n\n', {headers:{'content-type':'text/event-stream'}});
}
// Pi installs undici globals at startup. Keep the synthetic transport in place.
Object.defineProperty(globalThis, 'fetch', {get: () => fakeFetch, set: () => {}});
'''


@unittest.skipUnless(shutil.which('pi'), 'Pi CLI not installed')
class OfflineCLI(unittest.TestCase):
    def test_real_rpc(self):
        launch = pi.subprocess.Popen
        calls = []

        def offline(command, *, env, cwd, **kw):
            self.assertEqual(command[:3], ['pi', '--mode', 'rpc'])
            self.assertEqual(command[command.index('--model') + 1], SPEC)
            self.assertEqual(command[command.index('--system-prompt') + 1], PROMPT)
            self.assertFalse(kw['shell'])
            self.assertFalse(any(cwd.iterdir()))
            self.assertFalse(any(k.startswith('STORY_') for k in env))
            self.assertEqual(command.count('--extension'), 1)
            for flag in ('--no-builtin-tools', '--offline', '--no-session', '--no-extensions', '--no-skills',
                         '--no-prompt-templates', '--no-themes', '--no-context-files', '--no-approve'):
                self.assertIn(flag, command)
            options = env['NODE_OPTIONS'].split()
            self.assertIn('--permission', options)
            options.remove('--allow-net')
            mock = 'const PROMPT=' + json.dumps(PROMPT) + ';' + FETCH
            options.append('--import=data:text/javascript;base64,' + base64.b64encode(mock.encode()).decode())
            env['NODE_OPTIONS'] = ' '.join(options)
            env['ZAI_CODING_CN_API_KEY'] = 'offline-placeholder'
            return launch(command, env=env, cwd=cwd, **kw)

        def execute(command, timeout=20):
            calls.append((command, timeout))
            return dict(exit=7, text='failure') if command == 'second' else dict(exit=0, text='a\u2028b')

        def delivered():
            calls.append('ack')

        environ = dict(PATH=os.environ['PATH'], HOME='/nonexistent', STORY_TEST='excluded')
        with patch.object(os, 'environ', environ), patch.object(pi.subprocess, 'Popen', side_effect=offline) as popen:
            with pi.session(SPEC) as subject:
                self.assertIsNone(subject.identity['response_model'])
                self.assertEqual(subject.answer('one', execute, delivered), 'answer1')
                self.assertEqual(subject.answer('two', execute, delivered), 'answer2')
                self.assertEqual(subject.identity, dict(provider=PROVIDER, model=MODEL,
                                                        response_model=MODEL, executor='pi-rpc'))
            popen.assert_called_once()
            self.assertFalse(Path(popen.call_args.kwargs['cwd']).exists())
        self.assertEqual(calls, [('opaque\nline', 20), 'ack', ('second', 1.5), 'ack'])
