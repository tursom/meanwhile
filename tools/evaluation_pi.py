"""One ephemeral Pi CLI RPC process per game. Only the caller executes commands."""

from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock

from tools.guidance_cli import LIMIT, PROMPT


MODEL = 'zai-coding-cn/glm-5.3-flash'
_PROVIDER, _ID = MODEL.split('/')
_MAX_LINE = 16 * 1024 * 1024


def _require(ok, error='Invalid Pi RPC event'):
    if not ok:
        raise ChildProcessError(error)


def _object(value):
    _require(isinstance(value, dict))
    return value


def _decode(line):
    try:
        return _object(json.loads(line))
    except (ValueError, TypeError, RecursionError):
        raise ChildProcessError('Invalid Pi RPC encoding') from None


def _environment(root):
    # RPC setting changes persist in Pi's agent directory. Never share the host's
    # settings, prompts, model overrides or packages. Only Pi resolves its auth.
    agent = root / 'agent'
    agent.mkdir()
    (agent / 'settings.json').write_text(json.dumps({
        'cacheWarming': 'off', 'compaction': {'enabled': False},
        'retry': {'enabled': False, 'provider': {'maxRetries': 0}},
    }), encoding='utf-8')
    binary = shutil.which('pi')
    _require(binary, 'Pi CLI not found')
    package = next((p for p in Path(binary).resolve().parents if p.name == 'pi-coding-agent'), None)
    _require(package, 'Unsupported Pi CLI installation')
    options = ['--permission', '--allow-net', f'--allow-fs-read={package}',
               f'--allow-fs-read={root}', f'--allow-fs-write={root}']
    # Pi probes these exact paths for project trust even with --no-skills.
    options.extend(f'--allow-fs-read={p / ".agents/skills"}' for p in root.parents)
    auth = Path(os.environ.get('PI_CODING_AGENT_DIR') or '~/.pi/agent').expanduser().absolute() / 'auth.json'
    if auth.is_file():
        (agent / 'auth.json').symlink_to(auth)
        options.append(f'--allow-fs-read={auth}')
    _require(not any(c in arg for arg in options for c in '*"\\ \t\n\r'), 'Unsupported Pi path')
    env = {k: os.environ[k] for k in ('PATH', 'ZAI_CODING_CN_API_KEY') if k in os.environ}
    return dict(env, HOME=str(root), TMPDIR=str(root), PI_CODING_AGENT_DIR=str(agent),
                PI_OFFLINE='1', PI_TELEMETRY='0', NODE_OPTIONS=' '.join(options))


@contextmanager
def session(model):
    if model != MODEL:
        raise ValueError('Unsupported Pi model')
    with TemporaryDirectory() as directory:
        root = Path(directory)
        cwd = root / 'cwd'
        cwd.mkdir()
        extension = shutil.copyfile(Path(__file__).with_suffix('.ts'), root / 'evaluation_pi.ts')
        command = ['pi', '--mode', 'rpc', '--offline', '--no-session', '--no-builtin-tools',
                   '--no-extensions', '--no-skills', '--no-context-files', '--no-prompt-templates',
                   '--no-themes', '--no-approve', '--extension', str(extension),
                   '--model', MODEL, '--thinking', 'low', '--system-prompt', PROMPT]
        host, child = socket.socketpair()
        with host, child, host.makefile('rb') as events:
            host.settimeout(120)
            proc = subprocess.Popen(command, cwd=cwd, env=_environment(root), shell=False,
                                    stdin=child, stdout=child, stderr=subprocess.DEVNULL)
            child.close()
            try:
                yield _Subject(host, events, proc)
            finally:
                proc.kill()
                proc.wait()


class _Subject:
    def __init__(self, host, events, proc):
        self._host, self._events, self._proc = host, events, proc
        self._lock = Lock()
        self._serial = 0
        ready = self._expect('extension_ui_request')
        _require(ready.get('method') == 'notify' and ready.get('message') == 'bash-ready',
                 'Restricted Pi tool unavailable')
        self._request('set_auto_retry', enabled=False)
        self._request('set_auto_compaction', enabled=False)
        state = self._request('get_state')
        selected = _object(state.get('model'))
        _require((selected.get('provider'), selected.get('id')) == (_PROVIDER, _ID), 'Pi model mismatch')
        _require(state.get('autoCompactionEnabled') is False and not state.get('messageCount')
                 and not state.get('pendingMessageCount') and not state.get('isStreaming'))
        self.identity = dict(provider=selected['provider'], model=selected['id'],
                             response_model=None, executor='pi-rpc')

    def _send(self, **record):
        self._host.sendall(json.dumps(record, allow_nan=False).encode() + b'\n')

    def _expect(self, kind):
        while True:
            line = self._events.readline(_MAX_LINE)
            _require(line.endswith(b'\n'), 'Pi RPC disconnected or oversized event')
            event = _decode(line)
            if event.get('type') in ('message_start', 'message_update'):
                continue
            _require(event.get('type') == kind and not event.get('willRetry'))
            return event

    def _request(self, command, **params):
        self._serial += 1
        key = str(self._serial)
        self._send(type=command, id=key, **params)
        response = self._expect('response')
        _require(response.get('id') == key and response.get('command') == command
                 and response.get('success') is True, 'Pi RPC command rejected')
        return _object(response.get('data', {}))

    def _assistant(self, message):
        # Pi omits responseModel when the provider did not report a different ID.
        model = message.get('model')
        actual = message.get('responseModel', model)
        _require((message.get('provider'), model, actual) == (_PROVIDER, _ID, _ID), 'Pi model mismatch')
        self.identity['response_model'] = actual
        _require(message.get('stopReason') in ('stop', 'toolUse'), 'Incomplete Pi response')
        content = message.get('content')
        _require(isinstance(content, list))
        calls, text = [], []
        for block in content:
            kind = _object(block).get('type')
            if kind == 'text':
                _require(isinstance(block.get('text'), str))
                text.append(block['text'])
            elif kind == 'toolCall':
                args = _object(block.get('arguments'))
                key = block.get('id')
                timeout = args.get('timeout', 20)
                _require(block.get('name') == 'bash' and isinstance(key, str) and key
                         and not args.keys() - {'command', 'timeout'} and isinstance(args.get('command'), str)
                         and (type(timeout) is int or type(timeout) is float and math.isfinite(timeout)),
                         'Invalid Pi tool call')
                calls.append((key, args))
            else:
                _require(kind == 'thinking')
        _require(calls or message['stopReason'] == 'stop')
        return calls, ''.join(text)

    def _tool(self, key, args, execute, delivered):
        start = self._expect('tool_execution_start')
        _require(start.get('toolName') == 'bash' and start.get('toolCallId') == key and start.get('args') == args)
        dialog = self._expect('extension_ui_request')
        _require(dialog.get('method') == 'input' and dialog.get('title') == 'bash'
                 and isinstance(dialog.get('id'), str) and dialog['id']
                 and _decode(dialog.get('placeholder')) == {'id': key, 'call': args})
        result = _object(execute(args['command'], args.get('timeout', 20)))
        code, text = result.get('exit'), result.get('text')
        _require(type(code) is int and isinstance(text, str), 'Invalid executor result')
        self._send(type='extension_ui_response', id=dialog['id'], value=json.dumps(dict(exit=code, text=text)))

        # A successful socket write alone doesn't mean Pi committed the result to
        # the conversation. Wait for the matching final tool message, even on error.
        output = f'{text}\nCommand exited with code {code}' if code else text or '(no output)'
        content = [{'type': 'text', 'text': output}]
        end = self._expect('tool_execution_end')
        _require(end.get('toolName') == 'bash' and end.get('toolCallId') == key
                 and end.get('isError') is bool(code) and _object(end.get('result')).get('content') == content)
        message = _object(self._expect('message_end').get('message'))
        _require(message.get('role') == 'toolResult' and message.get('toolName') == 'bash'
                 and message.get('toolCallId') == key and message.get('isError') is bool(code)
                 and message.get('content') == content)
        delivered()

    def answer(self, player: str, execute, delivered) -> str | None:
        """Run one player message. A limit or failure terminates this game."""
        _require(self._lock.acquire(blocking=False), 'Pi RPC busy or closed')
        answer = None
        try:
            _require(self._proc.poll() is None and isinstance(player, str))
            answer = self._run(player, execute, delivered)
            return answer
        finally:
            # Only a settled answer permits another prompt on this stream.
            if answer is None:
                self._proc.kill()
            else:
                self._lock.release()

    def _run(self, player, execute, delivered):
        _require(self._request('prompt', message=player).get('disposition') == 'started')
        self._expect('agent_start')
        remaining = LIMIT
        while True:
            self._expect('turn_start')
            message = _object(self._expect('message_end').get('message'))
            while message.get('role') in ('system', 'user'):
                message = _object(self._expect('message_end').get('message'))
            _require(message.get('role') == 'assistant')
            calls, text = self._assistant(message)
            if len(calls) > remaining:
                return None
            remaining -= len(calls)
            _require(len({key for key, _ in calls}) == len(calls))
            for key, args in calls:
                self._tool(key, args, execute, delivered)
            self._expect('turn_end')
            if not calls:
                self._expect('agent_end')
                self._expect('agent_settled')
                _require(text.strip(), 'Empty Pi answer')
                return text
