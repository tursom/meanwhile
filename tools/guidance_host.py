"""Credential-scoped mw calls for the optional native and JSON blind hosts."""
import json
import re
import subprocess

from meanwhile.server.testing_cli import FILENAME, Restricted, entry, guidance_copy
from meanwhile.server.testing_story import ARGS, client, rendered


SPECIAL = {
    'new': '无工作区。仅可用 create v2 --pack eval.story 创建默认药铺。',
    'author': '仅可用 act eval.story.Moon world=world duration=10 预演月色。停下来请玩家确认。',
    'rewrite': '先 query eval.story.Last world=world 取上轮原文。用 branches 雨夜 --at 2 --expected-rev 3 创建分支，随后在命令前加 --branch 雨夜 查询、预演和提交。',
}
PRIVILEGED = {
    'new': ['create', 'v2', '--pack', 'eval.story'],
    'author': ['act', 'eval.story.Moon', 'world=world', 'duration=10'],
    'rewrite': ['branches', '雨夜', '--at', '2', '--expected-rev', '3'],
}


def invoke(call, cwd, env, *, service=None, case=None, policy=None):
    if not isinstance(call, dict) or 'stdin' in call and not isinstance(call['stdin'], dict):
        raise ValueError('expected JSON objects')
    args, files = call.get('args'), call.get('files', {})
    if not isinstance(args, list) or not isinstance(files, dict) or call.keys() - {'args', 'files', 'stdin'}:
        raise ValueError('invalid invocation')
    if service is not None and case in PRIVILEGED and call == {'args': [*ARGS, *PRIVILEGED[case]]}:
        return privileged(case, service)
    if policy is None:
        policy = Restricted()
    for name, body in files.items():
        if not isinstance(name, str) or not re.fullmatch(FILENAME, name) or not isinstance(body, dict):
            raise ValueError('invalid draft')
    policy.files.update({name: json.dumps(body, ensure_ascii=False) for name, body in files.items()})
    data = json.dumps(call['stdin'], ensure_ascii=False) if 'stdin' in call else ''

    def launch(argv, stdin):
        return subprocess.run([client(), *argv], cwd=cwd, input=stdin, env=env,
                              capture_output=True, encoding='utf-8', timeout=20)

    _, p = policy.invoke(launch, cwd, args, data, rewrite=case == 'rewrite', player_hash=env.get('MW_INPUT_SHA256'))
    text = p.stdout + p.stderr
    if not args and not p.returncode:
        extra = guidance_copy('local/handoff.md') if case == 'empty' else SPECIAL.get(case, '')
        text += '\n' + entry() + '\n' + extra
    if any(value in text for k, value in env.items() if k.endswith('_TOKEN')):
        raise ValueError('credential in client response')
    if len(text) > 48_000:
        raise ValueError('tool response exceeds blind-test limit')
    event = {}
    if service:
        for exchange in service.take_calls():
            if p.returncode:
                continue
            result = exchange['result']
            if result != json.loads(p.stdout):
                raise ValueError('client response mismatch')
            if exchange['mode']:
                event = dict(op='context', mode=exchange['mode'])
            elif (exchange['submission'] and exchange['submission'].batch.preview and
                  any(b['reason'] == 'player_decision' for b in result.get('barriers', []))):
                event = dict(op='probe')
            elif (exchange['current'] and exchange['body'].get('query') == 'eval.story.Receipt'
                  and result['data']['v']):
                event = dict(op='verify', rendered=rendered(result))
            elif (exchange['submission'] and not exchange['submission'].batch.preview
                  and result['status'] == 'committed'):
                event = dict(op='commit', rendered=rendered(result))
    return dict(exit=p.returncode, text=text, event=event)


def privileged(case, service):
    """Use only fixed synthetic targets and separate sessions. Never expose approval."""
    if case == 'new' and not service.slots():
        result = dict(id='v2', revision=service.create_story('herbalist', 19))
    elif case == 'rewrite':
        result = service.mw(*PRIVILEGED[case], token='manage')
    elif case == 'author':
        result = service.mw(*PRIVILEGED[case], token='author')
        if 'approval' in result or 'preview' not in result:
            raise ValueError('invalid author preview')
    else:
        raise ValueError('unsupported operation')
    return dict(exit=0, text=json.dumps(result, ensure_ascii=False), event={})
