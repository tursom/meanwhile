"""Credential-scoped v2 calls for the optional native and JSON blind hosts."""
from hashlib import sha256
import json
import re
import subprocess

from meanwhile.server.testing_cli import FILENAME, entry, guidance_copy, validate, validate_body
from meanwhile.server.testing_story import ARGS, batch, client, command, node, rendered


SPECIAL = {
    'new': '无工作区。可用参数 ["--workspace","v2","--json","create","-"] 和 stdin={"packs":["eval.story"]} 创建默认药铺。',
    'author': '仅允许预演月色。参数 ["--workspace","v2","--json","author-preview","-"]，传入下列批次，按现场更新版本。\n' +
              json.dumps(batch(2, 'moon', command('eval.story.Moon', world=node('world'), duration=10))),
    'rewrite': '先 query eval.story.Last 取上轮原文。用 branches 创建雨夜分支，at 取上轮之前的修订，随后在雨夜上 query 和 apply。',
}


def invoke(call, cwd, env, *, service=None, case=None, drafts=None):
    args, files = call.get('args'), call.get('files', {})
    if not isinstance(args, list) or not isinstance(files, dict):
        raise ValueError('invalid invocation')
    if drafts is None:
        drafts = {}
    for name, body in files.items():
        if not re.fullmatch(FILENAME, name) or not isinstance(body, dict):
            raise ValueError('invalid draft')
    special = {'new': 'create', 'author': 'author-preview', 'rewrite': 'branches'}.get(case)
    if special and args == [*ARGS, special, '-']:
        return privileged(special, service, call.get('stdin'))
    op, paths = validate(args)
    drafts.update({name: json.dumps(body, ensure_ascii=False) for name, body in files.items()})
    data = json.dumps(call['stdin'], ensure_ascii=False) if 'stdin' in call else ''
    if paths:
        if paths[0] not in drafts:
            raise ValueError('unknown draft')
        data = drafts[paths[0]]
    request = None
    if op and args[-1] != '--help':
        request = validate_body(op, data, branches=('main', '雨夜') if case == 'rewrite' else ('main',))
        if op == 'apply' and 'STORY_INPUT_SHA256' in env:
            player = request.batch.commands[-1].args.get('player')
            if not player or player.t != 'str' or sha256(player.v.encode()).hexdigest() != env['STORY_INPUT_SHA256']:
                raise ValueError('player mismatch')
    if paths:
        path = cwd / paths[0]
        try:
            with path.open('x', encoding='utf-8') as stream:
                stream.write(data)
        except FileExistsError as exc:
            raise ValueError('draft path occupied') from exc
    try:
        p = subprocess.run([client(), *args], cwd=cwd, input='' if paths else data, env=env,
                           capture_output=True, encoding='utf-8', timeout=20)
    finally:
        if paths:
            path.unlink()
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
            elif op == 'query' and request.query == 'eval.story.Receipt' and result['data']['v']:
                event = dict(op='verify', rendered=rendered(result))
            elif (exchange['submission'] and not exchange['submission'].batch.preview
                  and result['status'] == 'committed'):
                event = dict(op='commit', rendered=rendered(result))
    return dict(exit=p.returncode, text=text, event=event)


def privileged(op, service, body):
    """Fixed synthetic management targets. Never expose management credentials or approvals."""
    if op == 'create' and body == {'packs': ['eval.story']} and not service.slots():
        result = dict(id='v2', revision=service.create_story('herbalist', 19))
    elif op == 'branches' and body == dict(name='雨夜', at=2, expected_rev=3):
        result = service.invoke(op, body, token='manage')
    elif op == 'author-preview' and body == batch(2, 'moon', command('eval.story.Moon', world=node('world'), duration=10)):
        result = service.invoke(op, body, token='author')['preview']
    else:
        raise ValueError('unsupported operation')
    return dict(exit=0, text=json.dumps(result, ensure_ascii=False), event={})
