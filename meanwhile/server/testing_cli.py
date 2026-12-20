"""Restricted mw executor shared by blind tests and recorded experiments."""
from contextlib import ExitStack
from hashlib import sha256
import json
import re
import shlex
import subprocess
from time import monotonic

import yaml

from .testing_story import ARGS, GIVE, PREPARE, ROOT, TURN, client, draft_commands

LIMIT = 24
FILENAME = r'[A-Za-z0-9_][A-Za-z0-9_-]{0,47}\.json'
PUBLIC = {*ARGS, '--request-id', '--branch', 'main', 'look', 'query', 'draft', 'new', 'add', 'preview',
          'commit', 'reply', 'recover', 'show', 'discard', 'act', '--info'}
QUERIES = {'eval.story.Context', 'eval.story.Delta', 'eval.story.Last', 'eval.story.Receipt',
           'std.inventory.Inventory', 'std.inventory.Locate', 'std.building.InspectSource',
           'std.building.InspectDevice', 'std.building.Stock'}
GUIDANCE = ROOT / 'meanwhile/contracts/guidance/story'


def guidance_copy(relative):
    return (GUIDANCE / relative).read_text(encoding='utf8').split('---', 2)[2].strip()


def entry():
    sample = '\n'.join(map(shlex.join, draft_commands('t1', '玩家完整原文', '正文')))
    give, brew = [shlex.join(list(draft_commands('t1', 'p', 'n', action=a))[1]) for a in (GIVE, PREPARE)]
    summaries = [yaml.safe_load((GUIDANCE / f'operations/{op}.yaml').read_text(encoding='utf8'))['summary']
                 for op in ('give', 'prepare')]
    control = guidance_copy('templates/narration/control/brief.md').replace('{{actor_id}}', '玩家').replace('input ', 'player ')
    return f'''【本次工作区】只用 client/mw --workspace v2 --json ，以下每一行命令都须加此前缀，单次只执行一行。
先查现场，只读不提交。后续可用 Delta 和上次 step 查询变化。
query eval.story.Context world=world
query eval.story.Delta world=world since=0
推进示例，每轮使用新 request_id，Turn 的 request 与其一致，player 保留整条原文，narration 只写正文。复杂文本可用 player=@- 或 narration=@text.json，传入 {{"t":"str","v":"文本"}}。
{sample}
{control} 只在玩家明确执行时，在 draft new 和 draft add eval.story.Turn 之间插入相应动作。
交书 {summaries[0]}\n{give}
煮咖啡 {summaries[1]}\n{brew}
draft preview 只预演，核对转移或产物后用 commit 原稿提交。两阶段均可能 suspended，核对 barriers，按实际任务用 reply 任务ID true 或 false 续算，不可盲目确认，勿把预演当作提交。
若有 player_decision，停在该时刻，正文留给玩家决定。冲突后重查现场再新建草稿。回执丢失禁止重交，只读查询，填原 request：
query eval.story.Receipt world=world request=t1
提交成功只回复 story.turn 的 payload.v.rendered.v 原文，恢复时取查询行的 rendered.v。勿转述引导。'''


def public_args(args):
    return [a if a in PUBLIC else '<arg>' for a in args]


def validate(argv, *, rewrite=False):
    """Match complete invocations. mw also parses global flags *after* the verb."""
    if not isinstance(argv, list) or len(argv) > 20 or any(
            not isinstance(a, str) or not a or len(a) > 4096 or '\0' in a for a in argv):
        raise ValueError('invalid arguments')
    if not argv:
        return '', 'main', None
    args = argv.copy()
    flags = {}
    while args and args[0] in ('--workspace', '--branch', '--json', '--request-id'):
        flag = args.pop(0)
        if flag in flags or flag != '--json' and not args:
            raise ValueError('invalid flag')
        flags[flag] = True if flag == '--json' else args.pop(0)
    branch = flags.get('--branch', 'main')
    if (flags.get('--workspace') != 'v2' or not flags.get('--json') or not args
            or branch not in (('main', '雨夜') if rewrite else ('main',))):
        raise ValueError('invalid target')
    if '--request-id' in flags:
        if args != ['draft', 'new'] or not re.fullmatch('[A-Za-z0-9_][A-Za-z0-9_-]{0,63}', flags['--request-id']):
            raise ValueError('invalid request')
        return 'new', branch, None
    if args in (['look'], ['recover'], ['commit'], ['draft', 'discard'], ['draft', 'preview'], ['draft', 'show']):
        return args[-1], branch, None
    if args[0] == 'reply' and (len(args) == 3 and re.fullmatch(r'\w[\w.:-]*', args[1]) and args[2] in ('true', 'false')
                               or len(args) > 1 and all(re.fullmatch(r'\w[\w.:-]*=(true|false)', a) for a in args[1:])):
        return 'reply', branch, None
    if len(args) == 3 and args[0] == 'act' and args[1] in (GIVE, PREPARE, TURN) and args[2] == '--info':
        return 'info', branch, None
    if len(args) > 2 and args[0] == 'query' and args[1] in QUERIES:
        verb, words = 'query', args[2:]
    elif len(args) > 3 and args[:2] == ['draft', 'add'] and args[2] in (GIVE, PREPARE, TURN):
        verb, words = 'add', args[3:]
    else:
        raise ValueError('unsupported command')
    source = None
    for word in words:
        key, sep, value = word.partition('=')
        if not sep or not re.fullmatch('[a-z_]+', key) or key == 'token':
            raise ValueError('expected parameter')
        if value.startswith('@'):
            if source is not None or value != '@-' and not re.fullmatch(FILENAME, value[1:]):
                raise ValueError('invalid input source')
            source = value[1:]
    return verb, branch, source


class DeniedFile(ValueError):
    """A named input must have private provenance and an unoccupied path."""


class Restricted:
    """One private session. Validate the actual boxed draft before preview, commit and reply."""
    def __init__(self):
        self.files = {}
        self.drafts = {}

    def invoke(self, launch, cwd, args, data, *, rewrite=False, player_hash=None):
        verb, branch, source = validate(args, rewrite=rewrite)
        if bool(data) != (source == '-'):
            raise ValueError('unexpected or missing stdin')
        if verb in ('preview', 'commit', 'reply'):
            draft = self.drafts.get(branch, {})
            steps = draft.get('commands')
            if (not steps or steps[-1]['action'] != TURN or any(c['action'] not in (GIVE, PREPARE) for c in steps[:-1])
                    or steps[-1]['args']['request'] != {'t': 'str', 'v': draft['request_id']}):
                raise ValueError('expected one matching final Turn')
            player = steps[-1]['args']['player']
            if player_hash is not None and (player['t'] != 'str' or sha256(player['v'].encode()).hexdigest() != player_hash):
                raise ValueError('player mismatch')
        with ExitStack() as stack:
            if source and source != '-':
                if source not in self.files:
                    raise DeniedFile('unknown draft')
                path = cwd / source
                try:
                    with path.open('x', encoding='utf-8') as fp:
                        stack.callback(path.unlink)
                        fp.write(self.files[source])
                except FileExistsError as exc:
                    raise DeniedFile('draft path occupied') from exc
            if verb in ('new', 'add', 'discard'):
                self.drafts.pop(branch, None)
            p = launch(args, data)
        if not p.returncode and verb == 'add':
            self.drafts[branch] = json.loads(p.stdout)
        return verb, p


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
    if not words or words[0] not in ('client/mw', './client/mw'):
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
    def __init__(self, root, service, *, runner=None, observe=None, record_calls=None):
        if not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}', service.url) or not service.tokens['game']:
            raise ValueError('expected disposable service')
        self.cwd = root / 'cli'
        self.cwd.mkdir(mode=0o700)
        self.env = dict(HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'),
                        MW_URL=service.url, MW_TOKEN=service.tokens['game'])
        self.secrets = tuple(service.tokens.values())
        self.policy = Restricted()
        self.record_calls = record_calls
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
            if isinstance(command, str) and not command.lstrip().startswith(('client/mw', './client/mw', 'printf ', 'echo ', 'cat ')):
                denial = 'DENIED_NON_CLI'
            words, data = parse(command)
            if words[0] == 'cat':
                self.policy.files[words[2]] = data
                argv = ['cat', '>', '<json>']
                status, code, text = 0, None, ''
            else:
                args = words[1:]
                denial = 'DENIED_CLI_ARGS'

                def launch(args, data):
                    nonlocal argv
                    argv = ['client/mw', *public_args(args)]
                    if self.runner is None:
                        return subprocess.run([client(), *args], cwd=self.cwd, env=self.env, shell=False,
                                              input=data, capture_output=True, encoding='utf-8', timeout=min(timeout, 20))
                    return self.runner.invoke(index, args, stdin=data, timeout=min(timeout, 20), public_argv=argv)

                verb, p = self.policy.invoke(launch, self.cwd, args, data)
                status, text = p.returncode, p.stdout + p.stderr
                if not args and not status:
                    text += '\n' + entry()
                code = None
                if len(text) > 96000 or any(secret in text for secret in self.secrets):
                    status, code, text = 125, 'FILTERED', 'Output withheld.'
                else:
                    if self.runner is not None:
                        read = self.record_calls(index, p) if self.record_calls else False
                        self.pending_delivery = index, len(text), read
                    if status:
                        match = re.match(r'(?:HTTP \d{3} )?([A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+)\b', p.stderr)
                        code = match[1] if match and len(match[1]) <= 48 else 'CLI_ERROR'
        except (ValueError, RecursionError) as exc:
            status, code, text = 126, 'DENIED', 'Unsupported command or input. One permitted command per call.'
            if self.runner is not None:
                if isinstance(exc, DeniedFile):
                    denial = 'DENIED_FILE'
                self.runner.emit('tool.denied', {'error_code': denied_syntax(command, denial)}, turn_index=index)
        except subprocess.TimeoutExpired:
            status, code, text = 124, 'TIMEOUT', 'Command timed out.'
        except OSError:
            status, code, text = 125, 'IO_ERROR', 'Command unavailable.'
        row = dict(message=index, argv=argv, exit=status, error_code=code,
                   elapsed_ms=round((monotonic() - started) * 1000), chars=len(text))
        if self.observe is not None:
            modes = self.observe()
            if not status and verb == 'query' and modes:
                row['contexts'] = modes
        self.trace.append(row)
        return dict(exit=status, text=text)
