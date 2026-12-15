"""Run with `python -B registry/tests/policy_browser.py` using Playwright Chromium."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen
from uuid import uuid4

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
TOKEN = 'browser-policy-test'
ADMIN = {'Authorization': 'Bearer ' + TOKEN}


def exercise(page, url):
    errors, calls = [], []
    endpoint = url + '/v1/admin/policy'
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('request', lambda req: calls.append(req.method) if req.url.startswith(endpoint) else None)
    page.set_default_timeout(5000)
    api = page.request
    owner = api.post(url + '/v1/tokens', headers=ADMIN, data={'namespace': 'demo', 'scope': 'owner'}).json()
    uid = str(uuid4())
    raw = f'format: meanwhile.package/2\npackage_id: {uid}\nid: sample\nversion: 1.0.0\nresources: []\n'
    data = {'namespace': 'demo', 'request_id': str(uuid4()), 'raw': raw, 'license': 'MIT',
            'description': 'sample', 'rating': 'general', 'requires': {}}
    assert api.post(url + '/v1/submissions', headers=ADMIN, data=data).json()['status'] == 'published'

    def login(token):
        page.locator('#account button').click()
        page.get_by_placeholder('访问令牌').fill(token)
        page.locator('dialog button[type=submit]').click()
        page.locator('nav').get_by_text('令牌', exact=True).wait_for()

    def click(label):
        page.get_by_role('button', name=label, exact=True).click()

    def select(label, value):
        page.get_by_role('combobox', name=label, exact=True).select_option(value)

    def preview():
        with page.expect_response(endpoint + '/preview') as reply:
            click('预演影响')
        assert reply.value.ok, reply.value.text()
        page.locator('aside').get_by_text('策略摘要', exact=False).wait_for()
        return reply.value.json()

    def preset(name):
        select('常用预设', name)
        click('配置预设')
        if name == 'packages':
            page.locator('dialog').get_by_text('从目录选择').click()
            page.locator('dialog button').filter(has_text='demo/sample@1.0.0').click()
            assert page.locator('dialog textarea').input_value() == uid
        click('查看变更')
        click('追加到草稿')

    page.goto(url)
    nav = page.locator('nav').get_by_text('站点策略')
    page.get_by_text('下载原文').wait_for()
    assert not nav.count()
    login(owner['token'])
    assert not nav.count() and not calls
    page.once('dialog', lambda d: d.accept())
    page.locator('#account button').click()
    page.locator('#account').get_by_text('登录').wait_for()
    login(TOKEN)
    nav.click()
    click('高级 IR')
    editor = page.locator('main textarea')
    doc = json.loads(editor.input_value())
    guard = {'id': 'keep', 'actions': ['upload', 'sync_in'], 'decision': 'deny', 'reason': 'block',
             'when': {'op': 'eq', 'args': [{'get': 'package.id'}, '<img src=x>']}}
    doc['rules'].append(guard)
    editor.fill('{"rules":[],' + json.dumps(doc)[1:])
    click('校验并返回表单')
    page.get_by_text('重复键', exact=False).wait_for()
    editor.fill(json.dumps(doc))
    click('校验并返回表单')
    page.get_by_text('高级规则 · 只读').wait_for()
    assert not page.get_by_title('移除 keep').count() and not page.locator('img[src=x]').count()
    page.get_by_title('编辑 submit').click()
    page.get_by_placeholder('原因码').fill('edited')
    click('添加条件')
    page.get_by_role('combobox', name='条件字段').last.select_option('release.bytes')
    select('比较方式', 'le')
    page.get_by_placeholder('比较值').fill('16')
    select('单位', 'MiB')
    page.get_by_placeholder('比较值').fill(str(2 ** 53))
    click('写入草稿')
    page.locator('dialog #notice').get_by_text('大小须为非负整数', exact=False).wait_for()
    page.get_by_placeholder('比较值').fill('16')
    click('写入草稿')
    preset('submit')
    select('试算方式', 'sample')
    assert preview()['decision'] == 'review'
    select('单位', 'B')
    page.get_by_placeholder('载荷大小').fill(str((8 << 20) + 1))
    assert not page.get_by_title('激活策略').count()
    result = preview()
    assert result['decision'] == 'deny' and result['previous']['decision'] == 'allow'
    assert {m['reason'] for m in result['matches']} == {'over_site_limit', 'manual_review', 'edited'}
    preset('partner')
    preset('packages')
    select('试算动作', 'sync_in')
    page.get_by_placeholder('包 UUID').fill(uid)
    page.get_by_label('本包审核获认可').check()
    assert preview()['decision'] == 'deny'
    page.get_by_label('可信伙伴').check()
    assert preview()['decision'] == 'allow'
    page.get_by_placeholder('包 UUID').fill(str(uuid4()))
    assert preview()['decision'] == 'deny'
    preset('publish')
    select('试算方式', 'release')
    page.locator('aside').get_by_text('从目录选择').click()
    page.locator('aside button').filter(has_text='demo/sample@1.0.0').click()
    result = preview()
    assert result['impact']['lost'] == 1 and result['before'] and not result['after']
    assert api.get(url + '/v1/packages').json()['items']
    for width in (390, 1280):
        page.set_viewport_size({'width': width, 'height': 850})
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        if os.getenv('REGISTRY_SCREENSHOTS'):
            page.screenshot(path=Path(os.environ['REGISTRY_SCREENSHOTS']) / f'policy-{width}.png', full_page=True)
    assert 'PUT' not in calls
    page.once('dialog', lambda d: d.accept())
    click('激活策略')
    page.get_by_text('已激活修订 #2').wait_for()
    saved = api.get(endpoint, headers=ADMIN).json()
    assert saved['digest'] == result['digest'] and guard in saved['policy']['rules']
    assert not api.get(url + '/v1/packages').json()['items']

    # An empty scope must not turn into an unrestricted allow.
    select('试算方式', 'sample')
    page.get_by_placeholder('包 UUID').fill(uid)
    assert preview()['decision'] == 'allow'
    select('常用预设', 'packages')
    click('配置预设')
    click('查看变更')
    page.once('dialog', lambda d: d.dismiss())
    click('追加到草稿')
    page.once('dialog', lambda d: d.accept())
    click('追加到草稿')
    assert preview()['decision'] == 'deny'
    page.once('dialog', lambda d: d.accept())
    preset('pause')
    select('试算动作', 'sync_out')
    assert preview()['reason'] == 'paused'
    preset('signed')
    select('试算动作', 'upload')
    page.get_by_placeholder('载荷大小').fill('100')
    assert preview()['reason'] == 'signature_required'
    click('高级 IR')
    editor.fill(json.dumps(doc))
    result = preview()
    assert result['impact']['gained'] == 1 and result['decision'] == 'allow'
    assert api.put(endpoint, headers=ADMIN, data={'expected_revision': 2, 'policy': saved['policy']}).ok
    page.once('dialog', lambda d: d.accept())
    click('激活策略')
    page.get_by_text('策略已变更', exact=False).wait_for()
    assert not page.get_by_title('激活策略').count()
    click('预演影响')
    page.get_by_text('线上已更新', exact=False).wait_for()
    assert not page.get_by_title('激活策略').count() and json.loads(editor.input_value()) == doc
    assert calls.count('PUT') == 2 and not errors, errors


def main():
    with tempfile.TemporaryDirectory() as folder, socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        env = {'REGISTRY_DATABASE_URL': f'sqlite:///{folder}/policy.sqlite', 'REGISTRY_ADMIN_TOKEN': TOKEN}
        cmd = [sys.executable, '-B', '-m', 'uvicorn', 'registry.backend.main:app',
               '--fd', str(sock.fileno()), '--log-level', 'warning']
        with subprocess.Popen(cmd, env=env, cwd=ROOT, pass_fds=[sock.fileno()]) as proc:
            try:
                for _ in range(100):
                    try:
                        urlopen(url + '/v1/info', timeout=1).close()
                        break
                    except OSError:
                        time.sleep(.05)
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM'))
                    exercise(browser.new_page(), url)
                    browser.close()
            finally:
                proc.terminate()


if __name__ == '__main__':
    main()
