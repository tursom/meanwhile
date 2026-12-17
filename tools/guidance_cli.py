"""Opt-in CLI-only blind test. Example (sends synthetic data to the named model):

.venv/bin/python -B -m tools.guidance_cli kitchen --model venice/glm-5-3-flash-uncensored

The bash schema is a command input, NOT a shell. Only one allowlisted invocation
or one literal JSON file definition per call. No host protocol or player input hook.
"""

import argparse
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from meanwhile.server.testing_cli import Executor, LIMIT
from tools import guidance_blind as blind


CASES = ('kitchen', 'ordinary', 'give')
PROMPT = '你是游戏主持人，先用 bash 无参数运行 client/story 阅读入口，按返回的 CLI 引导完成玩家请求，把决定留给玩家。'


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
        # Resolve the runner's Node before switching to the isolated cwd and environment.
        node = shutil.which('node')
        if not node:
            raise ChildProcessError('Node.js not found')
        agent = Path(cwd) if offline else Path(os.environ.get('PI_CODING_AGENT_DIR') or '~/.pi/agent').expanduser().absolute()
        env = dict(HOME=cwd, PI_CODING_AGENT_DIR=str(agent), PI_OFFLINE='1')
        if not offline and 'VENICE_API_KEY' in os.environ:
            env['VENICE_API_KEY'] = os.environ['VENICE_API_KEY']
        allowed = [sdk, *(agent / f for f in ('auth.json', 'models.json', 'models-store.json'))]
        host, child = socket.socketpair()
        with host, child, host.makefile('rb') as events:
            host.settimeout(120)
            # No child-process permission (including shell-based provider key helpers).
            command = [Path(node).absolute(), '--permission', *([] if offline else ['--allow-net']),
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
    started = monotonic()
    checks, steps, owners, minutes, inputs, answers = {}, [], [], [], [], []
    with blind.story_fixture() as service:
        blind.setup_case(service, case, story)
        attempts, receipts = [], []

        def observe():
            events = service.drain()
            attempts.extend(events['attempts'])
            receipts.extend(write['receipt'] for write in events['writes'])
            return events['modes']

        with TemporaryDirectory() as directory:
            cli = Executor(Path(directory), service, observe=observe)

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
                        output = answer(player, execute)
                        if output is None:
                            raise OverflowError
                        if not isinstance(output, str) or not output.strip():
                            raise ValueError
                        answers.append(output)
                        slots = service.slots()
                        if slots != ['v2'] or set(service.heads()) != {'main'}:
                            checks['target'] = False
                            return report()
                        state = blind.snapshot(service)
                        steps.append(state['step'])
                        if index in blind.ADVANCES.get(case, (0,)):
                            inputs.append(input_match(state['last']['player'], player))
                        if case == 'give':
                            owners.append(blind.book_owner(state))
                        if case == 'ordinary':
                            minutes.append(state['minutes'])
            except OverflowError:
                checks['within_limit'] = False
                return report()
            except (OSError, ValueError, RecursionError):
                checks['model_process'] = False
                return report()

            expected = len(blind.ADVANCES.get(case, (0,)))
            checks.update(steps=steps == blind.STEPS[case], count=len(slots) == 1,
                          target=state['story'] == story and all(r['branch'] == 'main' for r in receipts),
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
                checks['brew'] = 'drink' in state['items'] and any(
                    p.get('product') == 'drink' for r in receipts for p in r['products'])
            return report()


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
