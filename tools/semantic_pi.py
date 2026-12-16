"""One isolated Pi JSON invocation per blind extraction. No grading or archive access."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory


def _thinking(model):
    # This route rejects the reasoning effort 'none' emitted for Pi's off level.
    return 'low' if model == 'gpt-6.3-astra' else 'off'


_PATH = '/usr/local/bin:/usr/bin:/bin'
_WORKSPACE = Path(__file__).resolve().parents[1]

# Pi trims piped input, fuzzy-matches --model, and appends cwd even to a custom
# prompt. This sole explicit extension has no tools. Fail before transmission;
# throwing from an extension handler alone would let Pi continue.
_GUARD = '''
export default function (pi) {
    let user, sent = false, identified = false;
    pi.on('input', event => {
        if (user !== undefined) process.exit(1);
        user = JSON.parse(event.text);
        return {action: 'transform', text: user};
    });
    pi.on('before_agent_start', (event, ctx) => {
        const systemPrompt = event.systemPromptOptions.customPrompt;
        if (!systemPrompt || event.prompt !== user || event.images?.length || pi.getActiveTools().length ||
            ctx.model?.provider !== 'yym' || ctx.model.id !== process.env.JUDGE_MODEL ||
            pi.getThinkingLevel() !== process.env.JUDGE_THINKING) process.exit(1);
        return {systemPrompt};
    });
    pi.on('before_provider_request', ({payload}) => {
        if (sent || payload?.model !== process.env.JUDGE_MODEL || payload.tools?.length) process.exit(1);
        sent = true;
    });
    // Responses can omit responseModel on the normalized assistant even when
    // the raw provider reports a different model. Check every reported ID.
    pi.on('provider_stream_event', ({data}) => {
        for (const id of [data?.model, data?.response?.model, data?.message?.model]) {
            if (id === undefined) continue;
            if (id !== process.env.JUDGE_MODEL) process.exit(1);
            identified = true;
        }
    });
    pi.on('message_end', ({message}) => {
        if (message.role === 'assistant' && (!sent || !identified || message.stopReason !== 'stop' ||
            message.content.some(block => block.type === 'toolCall'))) process.exit(1);
    });
}
'''


def _require(ok):
    if not ok:
        raise ValueError('Invalid Pi judge run')


def _environment(root, model):
    agent = root / 'agent'
    agent.mkdir()
    (agent / 'settings.json').write_text(json.dumps({
        'cacheWarming': 'off', 'compaction': {'enabled': False}, 'transport': 'sse',
        'retry': {'enabled': False, 'maxRetries': 0, 'provider': {'maxRetries': 0}},
    }), encoding='utf-8')
    binary = shutil.which('pi', path=_PATH)
    _require(binary)
    package = next(p for p in Path(binary).resolve().parents if p.name == 'pi-coding-agent')
    reads = [package, root, *(p / '.agents/skills' for p in root.parents)]
    # Only Pi resolves the custom provider and its credentials. Do not import
    # the host's settings, extensions, instructions, sessions or environment.
    source = Path(os.environ.get('PI_CODING_AGENT_DIR') or '~/.pi/agent').expanduser()
    for name in ('models.json', 'auth.json'):
        path = (source / name).resolve()
        if path.is_file():
            (agent / name).symlink_to(path)
            reads.append(path)
    for path in reads:
        _require(not path.is_relative_to(_WORKSPACE) and not _WORKSPACE.is_relative_to(path)
                 and not re.search(r'[\s*"\\]', str(path)))
    options = ['--permission', '--allow-net', f'--allow-fs-write={root}',
               *(f'--allow-fs-read={p}' for p in reads)]
    return dict(PATH=_PATH, HOME=str(root), TMPDIR=str(root), PI_CODING_AGENT_DIR=str(agent),
                PI_OFFLINE='1', PI_TELEMETRY='0', NODE_OPTIONS=' '.join(options),
                JUDGE_MODEL=model, JUDGE_THINKING=_thinking(model))


def _object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _answer(stdout, cwd, model, system, user):
    # JSONL framing is LF only. U+2028 and U+2029 are legal parts of a quote.
    _require(stdout.endswith(b'\n'))
    records = iter(stdout[:-1].split(b'\n'))

    def take(*kinds):
        event = json.loads(next(records).decode('utf-8'), object_pairs_hook=_object)
        _require(event['type'] in kinds and event.get('willRetry', False) is False)
        return event

    header = take('session')
    _require(header['cwd'] == str(cwd) and 'parentSession' not in header)
    take('agent_start')
    take('turn_start')
    messages = []
    for role in ('system', 'user'):
        msg = take('message_start')['message']
        _require(msg['role'] == role and take('message_end')['message'] == msg)
        messages.append(msg)
    # Pi records structured sections even when the guard forces the exact
    # preamble on the wire. No project context, addendum or tool declarations.
    prompt, request = messages
    _require(prompt['content'] == '' and not prompt.get('toolsAdded') and not prompt.get('toolsRemoved')
             and prompt['sections'] == {'preamble': system, 'cwd': f'<cwd>\n{cwd}\n</cwd>'})
    _require(request['content'] == [{'type': 'text', 'text': user}])

    def check_identity(msg):
        # Pi omits responseModel when there is no different reported version.
        _require(msg['role'] == 'assistant' and msg['provider'] == 'yym' and msg['model'] == model
                 and msg.get('responseModel', model) == model)

    start = take('message_start')['message']
    check_identity(start)
    _require(start['stopReason'] == 'pending' and start['content'] == [])
    while True:
        event = take('message_update', 'message_end')
        if event['type'] == 'message_end':
            break
        _require(event['assistantMessageEvent']['type'] in (
            'text_start', 'text_delta', 'text_end', 'thinking_start', 'thinking_delta', 'thinking_end'))
    msg = event['message']
    check_identity(msg)
    _require(msg['stopReason'] == 'stop' and msg['thinkingLevel'] == _thinking(model) and 'errorMessage' not in msg)
    text = []
    for block in msg['content']:
        if block['type'] == 'text':
            text.append(block['text'])
        else:
            _require(block['type'] == 'thinking')
    answer = ''.join(text)
    _require(answer.strip())
    turn = take('turn_end')
    _require(turn['message'] == msg and turn['toolResults'] == [])
    end = take('agent_end')
    _require(end['messages'] == [*messages, msg] and end['willRetry'] is False)
    take('agent_settled')
    _require(next(records, None) is None)
    return answer


class Judge:
    def __init__(self, model: str):
        if not isinstance(model, str) or not re.fullmatch(r'yym/[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}', model):
            raise ValueError('Expected explicit yym/model')
        self._model = model.split('/')[1]

    @property
    def identity(self) -> dict:
        return dict(provider='yym', model=self._model, response_model=self._model,
                    executor='pi-json', decoding=dict(thinking=_thinking(self._model)))

    def extract(self, system: str, user: str) -> str:
        if not all(isinstance(s, str) and s.strip() for s in (system, user)):
            raise ValueError('Expected nonempty judge prompts')
        try:
            with TemporaryDirectory(dir='/tmp') as directory:
                root = Path(directory)
                cwd = root / 'cwd'
                cwd.mkdir()
                guard = root / 'guard.ts'
                guard.write_text(_GUARD, encoding='utf-8')
                # A literal --system-prompt can be interpreted as a file name.
                prompt = root / 'system.txt'
                prompt.write_text(system, encoding='utf-8')
                command = ['pi', '--mode', 'json', '--print', '--offline', '--no-session', '--no-tools',
                           '--no-extensions', '--no-skills', '--no-context-files', '--no-prompt-templates',
                           '--no-themes', '--no-approve', '--extension', str(guard), '--provider', 'yym',
                           '--model', self._model, '--thinking', _thinking(self._model), '--system-prompt', str(prompt)]
                reply = subprocess.run(command, input=json.dumps(user).encode(), cwd=cwd, shell=False,
                                       env=_environment(root, self._model), stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, timeout=120)
                _require(reply.returncode == 0)
                return _answer(reply.stdout, cwd, self._model, system, user)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError,
                StopIteration, RuntimeError):
            # Never expose CLI diagnostics, partial output, configuration paths
            # or the original exception (including TimeoutExpired.cmd).
            pass
        raise ChildProcessError('Pi judge failed or returned an invalid response')
