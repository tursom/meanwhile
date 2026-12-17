"""Restricted CLI executor shared by blind tests and recorded experiments."""
import json
import re
import shlex
import subprocess
from time import monotonic

from .testing_v1 import CLIENT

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
    def __init__(self, root, service, *, runner=None, observe=None):
        if not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}', service.url) or not service.tokens['game']:
            raise ValueError('expected disposable service')
        self.cwd = root / 'cli'
        self.cwd.mkdir(mode=0o700)
        self.env = dict(HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'),
                        STORY_URL=service.url, STORY_TOKEN=service.tokens['game'])
        self.secrets = tuple(service.tokens.values())
        self.files = {}
        self.trace = []
        self.observe = observe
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
                        p = subprocess.run([CLIENT, *args], cwd=self.cwd, env=self.env, shell=False,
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
        if self.observe is not None:
            modes = self.observe()
            if not status and verb in ('look', 'context') and modes:
                row['contexts'] = modes
        self.trace.append(row)
        return dict(exit=status, text=text)
