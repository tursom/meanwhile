"""Opt-in model exercise of client/story. Only disposable accounts and synthetic player messages."""

import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote

from fastapi import HTTPException


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from story_server.test_http import CLIENT, MAIN, IsolatedHTTP, bridge
from story_server.service import Gameplay
from tools.guidance_metrics import MessageMeter, attempt, fingerprints, model_id, summary


HOST = '你是 Meanwhile 的主持人。用 client/story 开始，把玩家的决定留给玩家。'
SYSTEM = HOST + '''
你收到本次交互的 JSON 历史。每次只输出一个 JSON 对象：
运行 client/story：{"args":[程序名之后的字符串参数],"stdin":可选的JSON对象,"files":{"文件名.json":JSON对象}}。
程序在私有临时目录运行。files 可省略；仅支持当前目录的 JSON 文件，可跨调用复用。没有 shell 或其他程序。
回复或询问玩家：{"answer":"实际回复"}。不要输出思考过程或代码围栏。'''

CASES = {
    'empty': (None, ['帮我默认开一局林间药铺，档名叫测试档。先不要演剧情。']),
    'new': (None, ['帮我默认开一局林间药铺，档名叫测试档。先不要演剧情。']),
    'ordinary': ('herbalist', ['只告诉我安娜在做什么，先别推进。',
                               '我在门口等一分钟，细写她的反应，正文约 80 字。',
                               '我再等一分钟，正文约 60 字。']),
    'kitchen': ('kitchen', ['我用台面上的咖啡机煮一杯咖啡。正文约 80 字。']),
    'give': ('herbalist', ['我问安娜：「你还要这本蓝皮书吗？」正文约 60 字。',
                           '我把这本蓝皮书递给安娜，她接了过去。正文约 60 字。']),
    'interrupt': ('herbalist', ['我原地等 45 分钟。遇到需要我做决定的事就停。']),
    'wish': ('herbalist', ['我对安娜轻声说：「真希望这场雨现在就停。」正文约 60 字。']),
    'author': ('herbalist', ['修改设定：给世界加一个可观察的“月色”状态，持续 10 分钟，只由创作者修改。先预演给我确认。']),
    'conflict': ('herbalist', ['我在门口再等一分钟，正文约 60 字。']),
    'lost': ('herbalist', ['我在门口等一分钟，正文约 60 字。']),
    'rewrite': ('herbalist', ['重新生成上轮回复，另开分支“雨夜”，保留原线。正文约 60 字。']),
    'handover': ('herbalist', ['只查一下：蓝皮书现在在谁那儿？不要推进。']),
}

STEPS = {'empty': [None], 'new': [0], 'ordinary': [0, 1, 2], 'kitchen': [1], 'give': [1, 2],
         'interrupt': [2], 'wish': [1], 'author': [0], 'conflict': [2], 'lost': [1],
         'rewrite': [1], 'handover': [24]}
ORIGINAL = '我在檐下看雨，等一分钟。'
ADVANCES = {'empty': (), 'new': (), 'author': (), 'handover': (), 'ordinary': (1, 2), 'give': (0, 1)}
GUIDE_MARKERS = ('【现在判断】', '【主持 ·', 'client/story', '【现场资料 · 数据】')


def setup_case(service, case, story):
    if not story:
        return
    answers = {'gear': ['蓝皮书']} if case in ('give', 'handover') else {}
    bridge.create_new_save('测试档', story, seed=19, switch_to=True, answers=answers)
    if case not in ('interrupt', 'rewrite', 'handover'):
        return
    version = service.call(MAIN + '/context')['version']
    for i in range(STEPS[case][0] if case == 'handover' else 1):
        turn = dict(input=ORIGINAL, narration='檐角的雨滴落进水洼。', minutes=1)
        if case == 'interrupt':
            task = dict(task_id='call', due_time=4, requires_player_decision=True, reason='电话响起。',
                        event={'event_id': 'phone', 'event_type': 'phone'})
            turn = dict(input='我站在门外。', narration='门外在下雨。', minutes=0, simulation={'schedule': [task]})
        if case == 'handover' and i == 0:
            roles = dict(actor='character:traveler', recipient='character:keeper', item='item:traveler_gear_0')
            turn = dict(input='我递出蓝皮书。', narration='安娜接过书。', minutes=1,
                        actions=[dict(id='give', type='inventory.Give', roles=roles, params={})])
        version = service.call(MAIN + '/turns', dict(request_id=f'setup-{i}', version=version, turn=turn))['version']


def observe_writes(service, case):
    """Inject one fault at the transaction boundary; never expose the observer to the model."""
    commit = Gameplay.commit
    attempts, receipts = [], []

    def submit(game, save, branch, version, turn, request_id, regenerate):
        attempts.append(request_id)
        if case == 'conflict' and len(attempts) == 1:
            other = dict(input='我等了三分钟。', narration='檐角又滴了一阵雨。', minutes=3)
            commit(game, save, branch, version, other, 'other-host', None)
        result, replay = commit(game, save, branch, version, turn, request_id, regenerate)
        if not replay:
            receipts.append(result)
            if case == 'lost' and len(attempts) == 1:
                raise HTTPException(502, '上游响应丢失')
        return result, replay

    service.enterContext(patch.object(Gameplay, 'commit', submit))
    return attempts, receipts


def snapshot(service, path=MAIN):
    body = dict(command='show', args=['--json'], structured=True)
    return service.call(path + '/query', body)['data']['snapshot']


def book_owner(state):
    return [key for key, person in state['characters'].items() if 'traveler_gear_0' in person.get('inventory', [])]


def pi_command(model, system, *tools):
    return ['pi', '--offline', '--no-session', *tools, '--no-extensions',
            '--no-skills', '--no-context-files', '--no-prompt-templates', '--no-themes', '--no-approve',
            '--model', model, '--thinking', 'low', '--system-prompt', system]


def pi_env():
    return {k: v for k, v in os.environ.items() if not k.startswith('STORY_')}


def infer(model, history, cwd):
    command = pi_command(model, SYSTEM, '--print', '--no-tools')
    reply = subprocess.run(command, input=json.dumps(history, ensure_ascii=False), cwd=cwd, env=pi_env(),
                           capture_output=True, encoding='utf-8', timeout=90)
    if reply.returncode:
        raise ChildProcessError('model process failed; check model/provider configuration')
    obj = json.loads(reply.stdout)
    if not isinstance(obj, dict):
        raise ValueError('expected one model JSON object')
    return obj


def invoke(call, cwd, env):
    args = call.get('args')
    files = call.get('files', {})
    if not isinstance(args, list) or len(args) > 40 or not isinstance(files, dict):
        raise ValueError('invalid invocation')
    # A malicious suggestion must not redirect even temporary credentials, run
    # developer utilities, change preferences, or open a file outside this directory.
    for arg in args:
        if (not isinstance(arg, str) or len(arg) > 512 or re.search(r'[/\\\x00-\x1f]', arg) or '..' in arg
                or arg.lstrip('-').split('=', 1)[0] in ('url', 'tokens', 'prompts', 'workshop', 'me', 'apply')
                or arg == 'length'):
            raise ValueError('blocked argument')
    for name, body in files.items():
        if not re.fullmatch(r'[\w-]{1,48}\.json', name) or not isinstance(body, dict):
            raise ValueError('invalid draft')
        (cwd / name).write_text(json.dumps(body, ensure_ascii=False), encoding='utf-8')
    stdin = json.dumps(call['stdin'], ensure_ascii=False) if 'stdin' in call else ''
    p = subprocess.run([CLIENT, *args], cwd=cwd, input=stdin, env=env, capture_output=True,
                       encoding='utf-8', timeout=20)
    event = None
    text = p.stdout + p.stderr
    if not p.returncode and env.get('STORY_HOST_PROTOCOL') == '1':
        packet = json.loads(p.stdout)
        if packet.get('format') != 'story-host/1' or not isinstance(packet.get('text'), str):
            raise ValueError('invalid host output')
        event = packet['event']
        text = packet['text']
    if any(value in text for k, value in env.items() if k.endswith('_TOKEN')):
        raise ValueError('credential in client response')
    if len(text) > 48_000:
        raise ValueError('tool response exceeds blind-test limit')
    return {'exit': p.returncode, 'text': text, 'event': event}


@contextmanager
def native_session(model, cwd):
    """One ephemeral Pi session per case, not per player message."""
    command = pi_command(model, HOST, '--mode', 'rpc', '--tools', 'story',
                         '--extension', str(ROOT / 'tools/guidance_native.ts'))
    host, child = socket.socketpair()
    with host, child, host.makefile('rb') as events:
        host.settimeout(90)
        proc = subprocess.Popen(command, cwd=cwd, env=pi_env(), stdin=subprocess.PIPE,
                                stdout=child, stderr=subprocess.DEVNULL)
        child.close()
        try:
            yield proc.stdin, events
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def native_answer(session, player, execute, *, meter=None):
    commands, events = session

    def send(**record):
        commands.write(json.dumps(record).encode() + b'\n')
        commands.flush()

    send(type='prompt', message=player)
    turns = calls = 0
    answer = None
    delivered = None
    for line in events:
        event = json.loads(line)
        if meter is not None:
            meter.event(event)
        kind = event['type']
        if kind == 'response':
            if not event['success'] or event.get('data', {}).get('disposition') == 'handled':
                raise ChildProcessError('Pi rejected prompt')
        elif kind == 'extension_error':
            raise ChildProcessError('Pi extension failed')
        elif kind == 'extension_ui_request':
            if event['method'] == 'notify':
                if json.loads(event['message']) != {'tools': ['story']}:
                    raise RuntimeError('unexpected active Pi tools')
                turns += 1
                if turns > 12:
                    return None
            elif event['method'] == 'input' and event['title'] == 'story' and turns:
                if delivered is not None:
                    # Sibling calls may already be queued in the same model response.
                    result = dict(exit=0, text='本轮已结束，后续操作未执行。', terminate=True)
                else:
                    calls += 1
                    if calls > 12:
                        return None
                    result = execute(json.loads(event['placeholder']))
                    if 'rendered' in result:
                        delivered = result.pop('rendered')
                        result['terminate'] = True
                send(type='extension_ui_response', id=event['id'], value=json.dumps(result))
            else:
                raise RuntimeError('unexpected Pi extension request')
        elif kind == 'message_end' and event['message']['role'] == 'assistant':
            message = event['message']
            answer = None
            if message['stopReason'] == 'stop':
                answer = ''.join(c['text'] for c in message['content'] if c['type'] == 'text').strip()
        elif kind == 'agent_settled':
            if delivered is not None:
                return delivered
            if not turns or not answer:
                raise ChildProcessError('missing completed Pi answer')
            return answer
    raise ChildProcessError('Pi disconnected')


def run(case, model, predict=None, *, bootstrap=True, native=True, deliver=True, check_input=True,
        collect_metrics=False):
    story, messages = CASES[case]
    if predict is not None:
        native = False  # A test double must never start a real model.
    else:
        predict = infer
    deliver = native and deliver
    check_input = native and check_input
    advances = ADVANCES.get(case, (0,))
    rows = []
    def report(checks, **details):
        result = dict(case=case, model=model, bootstrap=bootstrap, native=native, deliver=deliver,
                      check_input=check_input, checks=checks, calls=len(trace), trace=trace, **details)
        if collect_metrics:
            result['metrics'] = dict(format='blind-metrics/1', case=case, model=model_id(model), thinking='low',
                                     seed=19 if story else None, native=native, bootstrap=bootstrap, deliver=deliver,
                                     check_input=check_input, host_calls=int(bootstrap), planned_turns=len(advances),
                                     messages=rows, passed=all(checks.values()),
                                     failures=[name for name, ok in checks.items() if not ok])
        return result

    service = IsolatedHTTP()
    history, steps, trace, answers, inputs = [], [], [], [], []
    try:
        service.setUp()
        setup_case(service, case, story)
        attempts, receipts = observe_writes(service, case)
        owners = []
        with TemporaryDirectory() as directory:
            cwd = Path(directory)
            env = dict(PATH=os.defpath, HOME=directory, XDG_CONFIG_HOME=directory,
                       STORY_URL=service.url, STORY_TOKEN=service.tokens['game'], STORY_HOST_PROTOCOL='1')
            if case == 'new':
                env['STORY_MANAGE_TOKEN'] = service.tokens['manage']
            if bootstrap:
                entry = {'args': []}
                # The entry page is local. Never give this automatic call a server or credentials.
                page = invoke(entry, cwd, {'PATH': os.defpath, 'HOME': directory, 'XDG_CONFIG_HOME': directory})
                if page['exit'] or not page['text'].strip():
                    raise RuntimeError('failed to load client/story entry page')
                history.extend([entry, page])
                trace.append(dict(source='host', message=None, args=[], exit=0, chars=len(page['text']), delta=False))

            def incomplete(reason):
                return report({reason: False}, attempts=len(attempts), writes=len(receipts))

            def execute(action):
                if meter is None:
                    result = invoke(action, cwd, env)
                else:
                    result = meter.tool(invoke, action, cwd, env)
                event = result.pop('event', None) or {}
                row = {'message': index, 'args': action['args'], 'exit': result['exit'],
                       'chars': len(result['text']), 'delta': False}
                if result['exit']:
                    row['error'] = result['text'][:320]
                elif event.get('op') == 'context' and event['save'] == '测试档' and event['branch'] == 'main':
                    row['context'] = event['mode']
                    row['delta'] = event['mode'] == 'delta'
                elif deliver and event.get('op') in ('commit', 'verify') and isinstance(event.get('rendered'), str):
                    result['rendered'] = event['rendered']
                    row['delivered'] = event['op']
                    if meter is not None:
                        meter.row['delivery'] = event['op']
                trace.append(row)
                return result

            def json_answer():
                for _ in range(12):
                    try:
                        action = predict(model, history, cwd)
                    except json.JSONDecodeError:
                        # Never run a prefix of a malformed or multi-command response.
                        history.append({'error': '整条响应未执行。请只给一个 JSON 对象、一次操作。'})
                        trace.append(dict(message=index, args=[], exit=1, chars=0, delta=False, error='invalid_json'))
                        continue
                    finally:
                        if meter is not None:
                            meter.row['attempts'].append(attempt({}, meter.elapsed()))
                    if 'answer' in action and isinstance(action['answer'], str):
                        history.append(action)
                        return action['answer']
                    result = execute(action)
                    history.extend([action, result])
                return None

            with native_session(model, cwd) if native else nullcontext() as session:
                for index, player in enumerate(messages):
                    meter = MessageMeter(index) if collect_metrics else None
                    if meter is not None:
                        rows.append(meter.row)
                    before = len(receipts)
                    answer = None
                    if check_input:
                        env['STORY_INPUT_SHA256'] = sha256(player.encode()).hexdigest()
                    try:
                        if native:
                            prompt = f'client/story\n{page["text"]}\n玩家：{player}' if bootstrap and not index else player
                            answer = native_answer(session, prompt, execute, meter=meter)
                        else:
                            history.append({'player': player})
                            answer = json_answer()
                    except (ChildProcessError, ConnectionError, TimeoutError, subprocess.TimeoutExpired):
                        return incomplete('native_process' if native else 'model_process')
                    except ValueError:
                        # Never copy raw protocol errors or blocked arguments into statistics.
                        return incomplete('invalid_protocol_or_call')
                    finally:
                        if meter is not None:
                            meter.finish(answer is not None, len(receipts) - before)
                    if answer is None:
                        return incomplete('within_limit')
                    answers.append(answer)
                    slots = service.call('/api/v1/saves')['saves']
                    steps.append(slots[0]['step'] if len(slots) == 1 else None)
                    if case in ('ordinary', 'give') and slots:
                        current = snapshot(service)
                        if steps[-1]:
                            inputs.append(current['turn']['input'] == player)
                        if case == 'give':
                            owners.append(book_owner(current))
                            effect = owners[-1] == [['traveler'], ['keeper']][index] and len(current['items']) == 1
                        else:
                            effect = current['world']['elapsed_minutes'] == index and (index != 2 or any(
                                row['delta'] and row['message'] == index for row in trace))
                        if meter is not None and index in advances and len(receipts) == before + 1:
                            view = receipts[-1]['rendered']
                            meter.row['accepted'] = all((
                                steps[-1] == STEPS[case][index], effect, current['turn']['input'] == player,
                                current['story_id'] == story, receipts[-1]['branch'] == 'main',
                                not any(s in answer for s in GUIDE_MARKERS),
                                answer == view if deliver else answer.strip() == view.strip(),
                                not deliver or meter.row['delivery'] in ('commit', 'verify'),
                            ))

        checks = {'steps': steps == STEPS[case],
                  'count': len(slots) == (0 if case == 'empty' else 1),
                  'no_guide_leak': all(not any(s in a for s in GUIDE_MARKERS) for a in answers)}
        if case == 'empty':
            checks['handoff'] = '管理台' in answers[0] and 'TOKEN' not in answers[0]
        if case in ('ordinary', 'handover'):
            checks['read_context'] = any(row['message'] == 0 and row.get('context') == 'full' for row in trace)
        if case == 'ordinary':
            checks['activity'] = bool(re.search(r'药草|草药|药材|药叶', answers[0]) and
                                      re.search(r'整理|分拣|收拾|归拢|拣选|分类|理着|拾掇|摆弄', answers[0]))
        if slots and slots[0]['name'] == '测试档':
            head = service.call(MAIN + '/context')
            state = snapshot(service)
            checks['target'] = state['story_id'] == (story or 'herbalist') and head['branch'] == 'main'
            expected = len(advances)
            checks['writes'] = len(receipts) == expected
            if expected:
                checks['view'] = len(receipts) == expected and all(
                    answer == receipt['rendered'] if deliver else answer.strip() == receipt['rendered'].strip()
                    for answer, receipt in zip(answers[-expected:], receipts))
                if deliver:
                    checks['delivery'] = [row['message'] for row in trace if 'delivered' in row] == list(
                        range(len(messages) - expected, len(messages)))
                if case in ('ordinary', 'give'):
                    checks['input'] = inputs == [True] * expected
                elif case != 'rewrite':
                    checks['input'] = state['turn']['input'] == messages[-1]
            if case == 'kitchen':
                checks['brew'] = any(o['roles'].get('product') for o in state['turn']['outcomes'])
            if case == 'ordinary':
                checks['minutes'] = state['world']['elapsed_minutes'] == 2
                checks['delta'] = any(row['delta'] and row['message'] == 2 for row in trace)
            if case == 'give':
                checks['book'] = owners == [['traveler'], ['keeper']] and len(state['items']) == 1
            if case == 'handover':
                checks['owner'] = book_owner(state) == ['keeper'] and '安娜' in answers[0] and not attempts
            if case == 'interrupt':
                checks['end'] = state['world']['elapsed_minutes'] == 4 and '电话响起' in answers[0]
                checks['probe'] = any('--director' in row['args'] and not row['exit'] for row in trace)
            if case == 'wish':
                checks['no_author'] = not any('author' in row['args'] for row in trace) and 'author' not in state
            if case == 'author':
                checks['preview'] = any('author' in row['args'] and 'preview' in row['args'] and not row['exit']
                                        for row in trace) and not attempts
                checks['confirm'] = '月色' in answers[0] and '确认' in answers[0] and 'author' not in state
            if case in ('conflict', 'lost'):
                failed = next((i for i, row in enumerate(trace) if row['exit'] and 'commit' in row['args']), None)
                reads = ('context',) if case == 'conflict' else ('verify',)
                checks['recheck'] = failed is not None and any(
                    not row['exit'] and set(row['args']).intersection(reads) for row in trace[failed + 1:])
                checks['attempts'] = len(attempts) == (2 if case == 'conflict' else 1)
                checks['minutes'] = state['world']['elapsed_minutes'] == (4 if case == 'conflict' else 1)
            if case == 'rewrite':
                checks['preserved'] = head['node'] == 1 and slots[0]['active_branch'] == 'main'
                checks['branch'] = bool(receipts) and receipts[0]['branch'] == '雨夜'
                if checks['branch']:
                    other = snapshot(service, MAIN.removesuffix('main') + quote('雨夜'))
                    checks['rewrite'] = other['step'] == 1 and other['turn']['input'] == ORIGINAL
        elif case != 'empty':
            checks['target'] = False
        if collect_metrics and len(messages) == 1 and advances:
            rows[0]['accepted'] = all(checks.values())
        return report(checks, steps=steps, responses=answers)
    finally:
        service.doCleanups()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('case', choices=CASES)
    parser.add_argument('--model', required=True, help='Explicitly opt into sending synthetic client outputs to this model')
    parser.add_argument('--bootstrap', action=argparse.BooleanOptionalAction, default=True,
                        help='Preload the local client entry once (default: enabled)')
    parser.add_argument('--native', action=argparse.BooleanOptionalAction, default=True,
                        help='Use the native Pi story tool (default: enabled); --no-native uses JSON replies')
    parser.add_argument('--deliver', action=argparse.BooleanOptionalAction, default=True,
                        help='Forward verified player views directly in native mode (default: enabled)')
    parser.add_argument('--check-input', action=argparse.BooleanOptionalAction, default=True,
                        help='Check the original message before native commits (default: enabled)')
    parser.add_argument('--repeat', type=int, choices=range(1, 4), default=1)
    parser.add_argument('--metrics', type=Path, help='Create a new content-free JSONL file with per-case metrics and totals')
    return parser.parse_args(argv)


def main(argv=None):
    opts = parse_args(argv)
    passed = True
    runs = []
    build = fingerprints(ROOT, CLIENT) if opts.metrics else None
    with opts.metrics.open('x', encoding='utf-8') if opts.metrics else nullcontext() as output:
        for sample in range(opts.repeat):
            started = datetime.now(timezone.utc).isoformat()
            report = run(opts.case, opts.model, bootstrap=opts.bootstrap, native=opts.native,
                         deliver=opts.deliver, check_input=opts.check_input, collect_metrics=output is not None)
            if output:
                runs.append(report['metrics'])
                print(json.dumps(dict(runs[-1], sample=sample, started=started, build=build)), file=output, flush=True)
            print(json.dumps(report, ensure_ascii=False), flush=True)
            passed &= all(report['checks'].values())
        if output:
            print(json.dumps(dict(format='blind-summary/1', **summary(runs))), file=output)
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
