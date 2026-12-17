"""Restricted CLI executor shared by blind tests and recorded experiments."""
import json
import re
import shlex
import subprocess
from time import monotonic

import yaml

from .testing_story import ARGS, GIVE, PREPARE, ROOT, TURN, client, query, turn

LIMIT = 24
FILENAME = r'[A-Za-z0-9_][A-Za-z0-9_-]{0,47}\.json'
PUBLIC = {*ARGS, '--help', '-', 'apply', 'query', 'resume', '--branch', 'main'}
GUIDANCE = ROOT / 'meanwhile/contracts/guidance/story'


def guidance_copy(relative):
    return (GUIDANCE / relative).read_text(encoding='utf8').split('---', 2)[2].strip()


def entry():
    def example(body):
        return json.dumps(body, ensure_ascii=False, separators=(',', ':'))

    sample = turn(2, 't1', '玩家完整原文', '正文', 1)
    give, brew = [turn(2, 't1', 'p', 'n', action=a)['batch']['commands'][0] for a in (GIVE, PREPARE)]
    summaries = [yaml.safe_load((GUIDANCE / f'operations/{op}.yaml').read_text(encoding='utf8'))['summary']
                 for op in ('give', 'prepare')]
    control = guidance_copy('templates/narration/control/brief.md').replace('{{actor_id}}', '玩家').replace('input ', 'player ')
    return f'''【本次工作区】只用 client/story --workspace v2 --json query|apply|resume - ，每次从标准输入传一个 JSON 对象。
先 query 现场，按返回的 revision 填 expected_rev。只读不提交。后续可用 Delta 和上次 step 查询变化。
{example(query())}
{example(query('Delta', since=0))}
推进时 apply 示例，每轮使用新 request_id，Turn 的 request 与其一致，player 保留整条原文，narration 只写正文。
{example(sample)}
{control} 只在玩家明确执行时，把相应动作插在 Turn 前。
交书 {summaries[0]}\n{example(give)}
煮咖啡 {summaries[1]}\n{example(brew)}
先设 batch.preview=true 预演，核对转移或产物，确认后用原稿 preview=false。返回 suspended 时核对 barriers，按实际 continuation 和 task_id 续算 resume。
{{"continuation":"返回值","payload":{{"kind":"barrier_replies","replies":{{"任务ID":{{"t":"bool","v":true}}}}}}}}
若有 player_decision，停在该时刻，正文留给玩家决定。冲突后重查现场。回执丢失只读 query，填原 request。
{example(query('Receipt', request='t1'))}
提交成功只回复 story.turn 的 payload.v.rendered.v 原文，恢复时取查询行的 rendered.v。勿转述引导。'''


def validate(argv):
    """Validate *tokens* before matching the complete command. No free-form flags."""
    if not argv:
        return '', []
    if len(argv) > 7 or any(not isinstance(a, str) or not a or len(a) > 160 for a in argv):
        raise ValueError
    args = argv.copy()
    flags = set()
    while args and args[0] in ('--workspace', '--branch', '--json'):
        flag = args.pop(0)
        if flag in flags:
            raise ValueError
        flags.add(flag)
        if flag != '--json' and (not args or args.pop(0) != ('v2' if flag == '--workspace' else 'main')):
            raise ValueError
    if '--workspace' not in flags or len(args) not in (1, 2) or args[0] not in ('query', 'apply', 'resume'):
        raise ValueError
    files = args[1:] if len(args) == 2 and args[1] not in ('-', '--help') else []
    if files and not re.fullmatch(FILENAME, files[0]):
        raise ValueError
    return args[0], files


def validate_body(verb, data, *, branches=('main',)):
    """Keep JSON targets fixed too. Never authorize a management operation."""
    from .routers.execution import Apply, Query, Resume
    request = {'apply': Apply, 'query': Query, 'resume': Resume}[verb].model_validate_json(data)
    if verb != 'resume' and request.branch not in branches:
        raise ValueError
    if verb == 'apply':
        commands = request.batch.commands
        if (request.batch.overlays or commands[-1].action != TURN or any(c.action == TURN for c in commands[:-1])
                or commands[-1].args.get('request') is None or commands[-1].args['request'].v != request.batch.request_id):
            raise ValueError
    if verb == 'query' and request.overlays:
        raise ValueError
    return request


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
    def __init__(self, root, service, *, runner=None, observe=None, record_calls=None):
        if not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}', service.url) or not service.tokens['game']:
            raise ValueError('expected disposable service')
        self.cwd = root / 'cli'
        self.cwd.mkdir(mode=0o700)
        self.env = dict(HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'),
                        STORY_URL=service.url, STORY_TOKEN=service.tokens['game'])
        self.secrets = tuple(service.tokens.values())
        self.files = {}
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
                if verb and args[-1] != '--help':
                    validate_body(verb, self.files[files[0]] if files else data)
                if files:
                    path = self.cwd / files[0]
                    with path.open('x', encoding='utf-8') as fp:
                        fp.write(self.files[files[0]])
                try:
                    if self.runner is None:
                        p = subprocess.run([client(), *args], cwd=self.cwd, env=self.env, shell=False,
                                           input=data, capture_output=True, encoding='utf-8', timeout=min(timeout, 20))
                    else:
                        p = self.runner.invoke(index, args, stdin=data, timeout=min(timeout, 20), public_argv=argv)
                finally:
                    if files:
                        path.unlink()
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
                        match = re.match(r'(?:story: )?(?:HTTP \d{3} [A-Za-z ]+ )?\[?([A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+)\b', p.stderr)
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
            if not status and verb == 'query' and modes:
                row['contexts'] = modes
        self.trace.append(row)
        return dict(exit=status, text=text)
