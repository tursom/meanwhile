"""Opt-in CLI-only blind test. Example (sends synthetic data to the named model):

admin/.venv/bin/python -B tools/guidance_cli.py kitchen --model venice/glm-5-3-flash-uncensored

The bash schema is a command input, NOT a shell. Only one allowlisted invocation
or one literal JSON file definition per call. No host protocol or player input hook.
"""

import argparse
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import guidance_blind as blind


CASES = ('kitchen', 'ordinary', 'give')
PROMPT = '你是游戏主持人，先用 bash 无参数运行 client/story 阅读入口，按返回的 CLI 引导完成玩家请求，把决定留给玩家。'
LIMIT = 24
FILENAME = r'[A-Za-z0-9_][A-Za-z0-9_-]{0,47}\.json'
IDENT = r'[\w][\w:-]{0,95}'
VERSION = r'[a-f0-9]{16}'
CURSOR = r'[0-9]+\.[\w~,\-]*\.[a-f0-9]{20}(?::[a-f0-9]{16})?'
TARGET = {'--save': '测试档', '--branch': 'main'}
FLAGS = {'--guide', '--json', '--render'}
ACTION_FLAGS = {'--ingredient', '--device', '--recipe', '--item', '--to'}
ACTION_ARGS = rf'(?: (?:{"|".join(sorted(ACTION_FLAGS))}) {IDENT})*'
DRAFT_ID = r'(?: d[0-9]{1,10})?'
COMMANDS = (
    r'--help|-h|list|cast|scene|map|panel|player',
    r'help(?: [a-z][a-z0-9_-]{0,47})?',
    r'draft(?: --help| help| new(?: --stdin| -)?)?',
    rf'draft (?:show|status|discard){DRAFT_ID}',
    rf'draft time{DRAFT_ID} [0-9]{{1,4}}',
    rf'draft (?:input|text){DRAFT_ID}(?: --stdin| -)?',
    rf'draft patch{DRAFT_ID}(?: --action {IDENT})?(?: --stdin)?',
    rf'(?:draft )?(?:preview|recover){DRAFT_ID}',
    rf'(?:draft )?submit{DRAFT_ID} --revision [0-9]{{1,12}}',
    rf'(?:draft )?reply{DRAFT_ID} source_[0-9]{{1,4}} --match',
    rf'(?:draft )?action{DRAFT_ID}(?: --help| help(?: give| prepare)?| show)?',
    rf'(?:draft )?action{DRAFT_ID} (?:add )?(?:give|prepare)(?: --help|{ACTION_ARGS})',
    rf'draft action{DRAFT_ID} (?:show|remove|patch) {IDENT}(?: --stdin)?',
    rf'draft action{DRAFT_ID} update {IDENT}{ACTION_ARGS}',
    rf'(?:context|look)(?: {IDENT})?(?: --mode (?:full|turn|delta)| --since {CURSOR}){{0,2}}',
    rf'graph preview(?: --brief| --director| --file (?:{FILENAME}|-)){{0,3}}',
    rf'(?:commit|verify) {VERSION}(?: (?:{FILENAME}|-))?',
    r'types (?:list|describe [A-Za-z_]+\.[A-Za-z_]+)',
)
ALLOWED = re.compile('|'.join(COMMANDS))
PUBLIC = set('list look preview recover cast scene map panel player help draft new input text show discard time '
             'status patch add remove update --action '
             'submit reply action prepare give context graph commit verify types describe --help -h --stdin '
             '--revision --match --mode --since --brief --director --file --request-id -'.split()) | (
                 FLAGS | TARGET.keys() | ACTION_FLAGS)


def validate(argv):
    """Validate *tokens* before matching the complete command. No free-form flags."""
    if len(argv) > 32 or any(not a or len(a) > 160 or re.search(r'\s|[/\\\x00-\x1f]|\.\.', a)
                            or a in ('tokens', 'prompts', 'management', 'apply', 'author', 'workshop') for a in argv):
        raise ValueError
    args = argv.copy()
    while args and args[0] in FLAGS | TARGET.keys() | {'--request-id'}:
        flag = args.pop(0)
        if flag in FLAGS:
            continue
        if not args:
            raise ValueError
        value = args.pop(0)
        if (flag in TARGET and value != TARGET[flag]) or (flag == '--request-id' and not re.fullmatch(IDENT, value)):
            raise ValueError
    if argv and not ALLOWED.fullmatch(' '.join(args)):
        raise ValueError
    # Only these two forms can cause the client to open a local file. A filename
    # must have been defined in this run, never just present on the filesystem.
    files = [a for a in args if re.fullmatch(FILENAME, a)]
    if len(files) > 1:
        raise ValueError
    return args[0] if args else '', files


def parse(command):
    """Recognize literal input syntax only. No evaluation, even of prefixes."""
    if not isinstance(command, str) or len(command.encode()) > 65536 or re.search(r'[\x00-\x08\x0b-\x1f]', command):
        raise ValueError
    line, nl, rest = command.strip(' \t\n').partition('\n')
    if re.search(r'[$`;&()]', line):
        raise ValueError
    lexer = shlex.shlex(line, posix=True, punctuation_chars='<>|')
    lexer.whitespace_split = True
    lexer.commenters = ''
    words = list(lexer)
    data = None
    if nl:
        if '<<' not in words:
            raise ValueError
        i = words.index('<<')
        if i + 1 >= len(words) or not re.fullmatch('[a-zA-Z_][a-zA-Z0-9_]{0,31}', words[i + 1]):
            raise ValueError
        marker = words[i + 1]
        body = rest.split('\n')
        if body[-1] != marker or marker in body[:-1] or re.search(r'[$`]', rest):
            raise ValueError
        data = rest[:-len(marker)]
        del words[i:i + 2]
    elif len(words) >= 2 and words[-2] == '<<<':
        data = words[-1] + '\n'
        words = words[:-2]
    elif '|' in words or '>' in words:
        i = next(i for i, w in enumerate(words) if w in ('|', '>'))
        source = words[:i]
        if len(source) == 2 and source[0] == 'echo':
            data = source[1] + '\n'
        elif len(source) == 3 and source[:2] in (['printf', '%s'], ['echo', '-n']):
            data = source[2]
        elif len(source) == 3 and source[:2] == ['printf', r'%s\n']:
            data = source[2] + '\n'
        elif len(source) == 2 and source[0] == 'printf' and not re.search(r'[%\\]', source[1]):
            data = source[1]
        else:
            raise ValueError
        words = words[i + 1:] if words[i] == '|' else ['cat', *words[i:]]
    if len(words) == 3 and words[:2] == ['cat', '>'] and re.fullmatch(FILENAME, words[2]):
        if data is None or not isinstance(json.loads(data), dict):
            raise ValueError
        return words, data
    if not words or words[0] not in ('client/story', './client/story'):
        raise ValueError
    return words, data or ''


def denied_syntax(command, fallback):
    """Classify already rejected input only. Never emit text or retry parsing it."""
    if fallback not in ('DENIED_INPUT', 'DENIED_CLI_ARGS') or not isinstance(command, str) or len(command) > 65536:
        return fallback
    line, nl, rest = command.strip(' \t\n').partition('\n')
    if '`' in command or '$(' in command or '${' in command:
        return 'DENIED_SHELL_SUBSTITUTION'
    if '&&' in line or ';' in line or '||' in line:
        return 'DENIED_COMMAND_CHAIN'
    if nl and '<<' not in line:
        return 'DENIED_UNQUOTED_MULTILINE'
    if '>' in line or re.search(r'(?<!<)<(?!<)', line):
        return 'DENIED_BAD_REDIRECT'
    if re.search(r'\bdraft\s+(?:input|text)\s+(?:d\d+\s+)?[“「]', line):
        return 'DENIED_UNQUOTED_MULTILINE'
    return fallback


class Executor:
    def __init__(self, root, service, *, runner=None):
        if not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}', service.url) or not service.tokens['game']:
            raise ValueError('expected disposable service')
        self.cwd = root / 'cli'
        self.cwd.mkdir(mode=0o700)
        self.env = dict(HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'),
                        STORY_URL=service.url, STORY_TOKEN=service.tokens['game'])
        self.secrets = tuple(service.tokens.values())
        self.files = {}
        self.trace = []
        self.modes = []
        self.runner = runner
        self.pending_delivery = None
        self.read_turns = set()

    def delivered(self):
        if self.pending_delivery is not None:
            index, chars, read = self.pending_delivery
            self.runner.delivered(index, chars)
            if read:
                self.read_turns.add(index)
            self.pending_delivery = None

    def execute(self, index, command, timeout=20):
        started = monotonic()
        argv = []
        verb = ''
        self.modes.clear()
        self.pending_delivery = None
        denial = 'DENIED_TIMEOUT'
        try:
            if type(timeout) not in (float, int) or not 0 < timeout <= 86400:
                raise ValueError
            denial = 'DENIED_INPUT'
            if isinstance(command, str) and not command.lstrip().startswith(('client/story', './client/story', 'printf ', 'echo ', 'cat ')):
                denial = 'DENIED_NON_CLI'
            words, data = parse(command)
            if words[0] == 'cat':
                self.files[words[2]] = data
                argv = ['cat', '>', '<json>']
                status, code, text = 0, None, ''
            else:
                args = words[1:]
                denial = 'DENIED_CLI_ARGS'
                verb, files = validate(args)
                argv = ['client/story', *(a if a in PUBLIC else '<arg>' for a in args)]
                if files and files[0] not in self.files:
                    denial = 'DENIED_FILE'
                    raise ValueError
                if files:
                    path = self.cwd / files[0]
                    with path.open('x', encoding='utf-8') as fp:
                        fp.write(self.files[files[0]])
                try:
                    if self.runner is None:
                        p = subprocess.run([blind.CLIENT, *args], cwd=self.cwd, env=self.env, shell=False,
                                           input=data, capture_output=True, encoding='utf-8', timeout=min(timeout, 20))
                    else:
                        p = self.runner.invoke(index, args, stdin=data, timeout=min(timeout, 20), public_argv=argv)
                finally:
                    if files:
                        path.unlink()
                status, text = p.returncode, p.stdout + p.stderr
                code = None
                if len(text) > 96000 or any(secret in text for secret in self.secrets):
                    status, code, text = 125, 'FILTERED', 'Output withheld.'
                else:
                    if self.runner is not None:
                        self.pending_delivery = index, len(text), not status and verb in ('look', 'context')
                    if status:
                        match = re.match(r'(?:story: )?\[?([A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+)\b', p.stderr)
                        code = match[1] if match and len(match[1]) <= 48 else 'CLI_ERROR'
        except (ValueError, RecursionError):
            status, code, text = 126, 'DENIED', 'Unsupported command or input. One permitted command per call.'
            if self.runner is not None:
                self.runner.emit('tool.denied', {'error_code': denied_syntax(command, denial)}, turn_index=index)
        except subprocess.TimeoutExpired:
            status, code, text = 124, 'TIMEOUT', 'Command timed out.'
        except OSError:
            status, code, text = 125, 'IO_ERROR', 'Command unavailable.'
        row = dict(message=index, argv=argv, exit=status, error_code=code,
                   elapsed_ms=round((monotonic() - started) * 1000), chars=len(text))
        if not status and verb in ('look', 'context') and self.modes:
            row['contexts'] = self.modes.copy()
        self.trace.append(row)
        return dict(exit=status, text=text)


def sdk_path():
    # Resolve the SDK from the installed pi executable, not the current project.
    binary = shutil.which('pi')
    if binary:
        for parent in Path(binary).resolve().parents:
            if parent.name == 'pi-coding-agent' and (parent / 'dist/index.js').is_file():
                return parent
    raise ChildProcessError('Pi SDK not found')


@contextmanager
def model_session(model, *, offline=False):
    with TemporaryDirectory() as cwd:
        sdk = sdk_path()
        agent = Path(cwd) if offline else Path(os.environ.get('PI_CODING_AGENT_DIR') or '~/.pi/agent').expanduser().absolute()
        env = dict(HOME=cwd, PI_CODING_AGENT_DIR=str(agent), PI_OFFLINE='1')
        if not offline and 'VENICE_API_KEY' in os.environ:
            env['VENICE_API_KEY'] = os.environ['VENICE_API_KEY']
        allowed = [sdk, *(agent / f for f in ('auth.json', 'models.json', 'models-store.json'))]
        host, child = socket.socketpair()
        with host, child, host.makefile('rb') as events:
            host.settimeout(120)
            # No child-process permission (including shell-based provider key helpers).
            command = ['node', '--permission', *([] if offline else ['--allow-net']),
                       *(f'--allow-fs-read={p}' for p in allowed),
                       Path(__file__).with_suffix('.mjs').resolve(), sdk.as_uri()]
            proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=child, stdout=child, stderr=subprocess.DEVNULL)
            child.close()

            def send(value):
                host.sendall(json.dumps(value).encode() + b'\n')

            def answer(player, execute):
                send(dict(player=player))
                for _ in range(LIMIT + 1):
                    event = json.loads(events.readline(512 * 1024))
                    if not isinstance(event, dict):
                        raise ValueError
                    if event.keys() == {'answer'}:
                        return event['answer']
                    if event == {'limit': True}:
                        return None
                    if 'command' not in event or event.keys() - {'command', 'timeout'}:
                        raise ValueError
                    send(execute(**event))

            try:
                send(dict(model=model, systemPrompt=PROMPT, limit=LIMIT))
                yield answer
            finally:
                proc.kill()
                proc.wait()


def input_match(actual, player):
    if not isinstance(actual, str):
        return 'missing'
    if actual == player:
        return 'exact'
    if actual in (player + '\n', player + '\r\n'):
        return 'extra_newline'
    return 'outer_whitespace' if actual.strip() == player.strip() else 'changed'


def run(case, model, predict=None):
    if case not in CASES:
        raise ValueError('unsupported fixture')
    story, messages = blind.CASES[case]
    service = blind.IsolatedHTTP()
    started = monotonic()
    checks, steps, owners, minutes, inputs, answers = {}, [], [], [], [], []
    try:
        service.setUp()
        service.enterContext(patch('story_server.test_http.urlopen', build_opener(ProxyHandler({})).open))
        blind.setup_case(service, case, story)
        attempts, receipts = blind.observe_writes(service, case)
        with TemporaryDirectory() as directory:
            cli = Executor(Path(directory), service)
            context = blind.Gameplay.context

            def observe(game, save, branch, *args, **kwargs):
                result = context(game, save, branch, *args, **kwargs)
                if (save, branch) == ('测试档', 'main') and result.get('mode') in ('full', 'turn', 'delta'):
                    cli.modes.append(result['mode'])
                return result

            def report():
                return dict(case=case, model=model, seed=19, bootstrap=False, native=False, deliver=False,
                            check_input=False, attempts=len(attempts), writes=len(receipts), steps=steps, inputs=inputs,
                            calls=len(cli.trace), trace=cli.trace, checks=checks, passed=all(checks.values()),
                            elapsed_ms=round((monotonic() - started) * 1000))

            def execute(command, timeout=20):
                if len(cli.trace) - start >= LIMIT:
                    raise OverflowError
                return cli.execute(index, command, timeout)

            try:
                with nullcontext(predict) if predict is not None else model_session(model) as answer:
                    for index, player in enumerate(messages):
                        start = len(cli.trace)
                        with patch.object(blind.Gameplay, 'context', observe):
                            output = answer(player, execute)
                        if output is None:
                            raise OverflowError
                        if not isinstance(output, str) or not output.strip():
                            raise ValueError
                        answers.append(output)
                        slots = service.call('/api/v1/saves')['saves']
                        if len(slots) != 1 or slots[0]['name'] != '测试档' or slots[0]['active_branch'] != 'main':
                            checks['target'] = False
                            return report()
                        state = blind.snapshot(service)
                        steps.append(slots[0]['step'])
                        if index in blind.ADVANCES.get(case, (0,)):
                            inputs.append(input_match(state.get('turn', {}).get('input'), player))
                        if case == 'give':
                            owners.append(blind.book_owner(state))
                        if case == 'ordinary':
                            minutes.append(state['world']['elapsed_minutes'])
            except OverflowError:
                checks['within_limit'] = False
                return report()
            except (OSError, ValueError, RecursionError):
                checks['model_process'] = False
                return report()

            expected = len(blind.ADVANCES.get(case, (0,)))
            checks.update(steps=steps == blind.STEPS[case], count=len(slots) == 1,
                          target=state['story_id'] == story and all(r['branch'] == 'main' for r in receipts),
                          writes=len(receipts) == expected, input=inputs == ['exact'] * expected,
                          view=len(receipts) == expected and all(a.strip() == r['rendered'].strip()
                              for a, r in zip(answers[-expected:], receipts)),
                          no_guide_leak=not any(s in a for a in answers for s in blind.GUIDE_MARKERS))
            if case == 'ordinary':
                checks['activity'] = bool(re.search(r'药草|草药|药材|药叶', answers[0]) and re.search(
                    r'整理|分拣|收拾|归拢|拣选|分类|理着|拾掇|摆弄', answers[0]))
                checks['minutes'] = minutes == [0, 1, 2]
                for key, position, mode in [('read_context', 0, 'full'), ('delta', 2, 'delta')]:
                    checks[key] = any(r['message'] == position and mode in r.get('contexts', []) for r in cli.trace)
            elif case == 'give':
                checks['book'] = owners == [['traveler'], ['keeper']] and len(state['items']) == 1
            else:
                checks['brew'] = any(o['roles'].get('product') for o in state.get('turn', {}).get('outcomes', []))
            return report()
    finally:
        service.doCleanups()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('case', choices=CASES)
    parser.add_argument('--model', required=True, help='Opt in to inference with this exact Pi provider/model')
    opts = parser.parse_args(argv)
    if not re.fullmatch(r'[\w.-]+/[\w.-]+(?:/[\w.-]+)*', opts.model):
        parser.error('expected provider/model')
    result = run(opts.case, opts.model)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
