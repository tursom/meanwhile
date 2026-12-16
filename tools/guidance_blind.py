"""Opt-in model exercise of client/story. Only disposable accounts and synthetic player messages."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from story_server.test_http import CLIENT, MAIN, IsolatedHTTP, bridge


SYSTEM = '''你是 Meanwhile 的主持人。用 client/story 开始，把玩家的决定留给玩家。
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
}


def infer(model, history, cwd):
    # No shell, context files, ambient extensions, tools, session or persisted conversation.
    command = ['pi', '--offline', '--print', '--no-session', '--no-tools', '--no-extensions',
               '--no-skills', '--no-context-files', '--no-prompt-templates', '--no-themes', '--no-approve',
               '--model', model, '--thinking', 'low', '--system-prompt', SYSTEM]
    env = {k: v for k, v in os.environ.items() if not k.startswith('STORY_')}
    reply = subprocess.run(command, input=json.dumps(history, ensure_ascii=False), cwd=cwd, env=env,
                           capture_output=True, encoding='utf-8', timeout=90)
    if reply.returncode:
        raise RuntimeError('model process failed; check model/provider configuration')
    obj = json.loads(reply.stdout)
    if not isinstance(obj, dict):
        raise ValueError('expected one model JSON object')
    return obj


def invoke(call, cwd, env):
    args = call['args']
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
    text = p.stdout + p.stderr
    if any(value in text for k, value in env.items() if k.endswith('_TOKEN')):
        raise ValueError('credential in client response')
    if len(text) > 48_000:
        raise ValueError('tool response exceeds blind-test limit')
    return {'exit': p.returncode, 'text': text}


def run(case, model, predict=infer):
    story, messages = CASES[case]
    service = IsolatedHTTP()
    history, steps, trace, answers = [], [], [], []
    try:
        service.setUp()
        if story:
            bridge.create_new_save('测试档', story, seed=19, switch_to=True)
        with TemporaryDirectory() as directory:
            cwd = Path(directory)
            env = dict(PATH=os.defpath, HOME=directory, XDG_CONFIG_HOME=directory,
                       STORY_URL=service.url, STORY_TOKEN=service.tokens['game'])
            if case == 'new':
                env['STORY_MANAGE_TOKEN'] = service.tokens['manage']
            for index, player in enumerate(messages):
                history.append({'player': player})
                for _ in range(12):
                    action = predict(model, history, cwd)
                    if 'answer' in action and isinstance(action['answer'], str):
                        answers.append(action['answer'])
                        history.append(action)
                        break
                    result = invoke(action, cwd, env)
                    history.extend([action, result])
                    row = {'message': index, 'args': action['args'], 'exit': result['exit'],
                           'chars': len(result['text']), 'delta': '【上下文】delta' in result['text']}
                    if result['exit']:
                        row['error'] = result['text'][:320]
                    trace.append(row)
                else:
                    return dict(case=case, model=model, checks={'within_limit': False}, calls=len(trace), trace=trace)
                slots = service.call('/api/v1/saves')['saves']
                steps.append(slots[0]['step'] if len(slots) == 1 else None)

        checks = {'steps': steps == {'empty': [None], 'new': [0], 'ordinary': [0, 1, 2], 'kitchen': [1]}[case],
                  'count': len(slots) == (0 if case == 'empty' else 1),
                  'no_guide_leak': all(not any(s in a for s in ('【现在判断】', '【主持 ·', 'client/story',
                                                               '【现场资料 · 数据】')) for a in answers)}
        if case == 'empty':
            checks['handoff'] = '管理台' in answers[0] and 'TOKEN' not in answers[0]
        if slots and slots[0]['name'] == '测试档':
            head = service.call(MAIN + '/context')
            data = service.call(MAIN + '/query', {'command': 'show', 'args': ['--json'], 'structured': True})
            snapshot = data['data']['snapshot']
            checks['target'] = snapshot['story_id'] == (story or 'herbalist') and head['branch'] == 'main'
            if story:
                checks['input'] = snapshot['turn']['input'] == messages[-1]
                checks['view'] = answers[-1].strip() == service.call(MAIN + '/query', {'command': 'show'})['text'].split('\n', 1)[-1].strip()
            if case == 'kitchen':
                checks['brew'] = any(o['roles'].get('product') for o in snapshot['turn']['outcomes'])
            if case == 'ordinary':
                checks['minutes'] = snapshot['world']['elapsed_minutes'] == 2
                checks['delta'] = any(row['delta'] and row['message'] == 2 for row in trace)
        elif case != 'empty':
            checks['target'] = False
        return dict(case=case, model=model, steps=steps, checks=checks, calls=len(trace), trace=trace,
                    responses=answers)
    finally:
        service.doCleanups()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('case', choices=CASES)
    parser.add_argument('--model', required=True, help='Explicitly opt into sending synthetic client outputs to this model')
    parser.add_argument('--repeat', type=int, choices=range(1, 4), default=1)
    opts = parser.parse_args()
    passed = True
    for _ in range(opts.repeat):
        report = run(opts.case, opts.model)
        print(json.dumps(report, ensure_ascii=False), flush=True)
        passed &= all(report['checks'].values())
    sys.exit(0 if passed else 1)
