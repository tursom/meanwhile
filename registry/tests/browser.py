"""Optional real-browser smoke test, run from the repository root."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def exercise(page, url):
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.set_default_timeout(5000)
    page.goto(url)
    page.locator('#account button').click()
    page.get_by_placeholder('访问令牌').fill('browser-test')
    page.locator('dialog button[type=submit]').click()
    page.get_by_role('button', name='发布资源包').click()
    page.get_by_placeholder('作者命名空间').fill('demo')
    raw = (b'# test\r\nformat: meanwhile.package/2\r\npackage_id: 0f3d872c-a35b-4bd8-83b3-bca51ae27543\r\n'
           b'id: sample\r\nversion: 1.0.0\r\nresources: []\r\n')
    page.locator('[type=file]').set_input_files({'name': 'package.yaml', 'mimeType': 'text/plain', 'buffer': raw})
    page.get_by_placeholder('例如 CC-BY-4.0').fill('MIT')
    page.locator('textarea').fill('测试 <img src=x>')
    page.get_by_text('上传并预览').click()
    page.locator('[type=checkbox]').check()
    page.get_by_text('提交审核').click()
    page.locator('main').get_by_text('待审核', exact=True).wait_for()
    page.locator('nav').get_by_text('审核').click()
    page.get_by_text('审阅').click()
    page.get_by_text('批准发布').click()
    page.get_by_text('暂无待审稿件').wait_for()
    page.locator('nav').get_by_text('资源目录').click()
    with page.expect_download() as download:
        page.get_by_text('下载原文').click()
    assert download.value.path().read_bytes() == raw
    assert not page.locator('img[src=x]').count()
    for width in [1280, 390]:
        page.set_viewport_size({'width': width, 'height': 860})
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        if os.getenv('REGISTRY_SCREENSHOTS'):
            page.screenshot(path=ROOT / '.tmp' / f'catalog-{width}.png', full_page=True)
    page.once('dialog', lambda dialog: dialog.accept())
    page.locator('#account button').click()
    page.locator('#account').get_by_text('登录').click()
    page.get_by_text('注册', exact=True).click()
    page.get_by_placeholder('作者命名空间').fill('curator')
    for placeholder in ('密码', '确认密码'):
        page.get_by_placeholder(placeholder, exact=True).fill('browser-only-demo-password')
    page.get_by_text('注册并登录').click()
    page.get_by_text('加入整合包', exact=True).click()
    page.locator('nav').get_by_text('整合包').click()
    page.get_by_placeholder('整合包 ID').fill('my_bundle')
    page.get_by_placeholder('例如 CC-BY-4.0').fill('MIT')
    page.get_by_text('预览整合包').click()
    preview = json.loads(page.locator('dialog pre').last.inner_text())
    assert preview['format'] == 'meanwhile.package/2'
    assert preview['dependency_ids'] == {'sample': '0f3d872c-a35b-4bd8-83b3-bca51ae27543'}
    page.locator('[type=checkbox]').check()
    page.get_by_text('提交审核').click()
    page.locator('main').get_by_text('curator/my_bundle@1.0.0', exact=True).first.wait_for()
    page.goto(url + '/#demo/sample@1.0.0')
    page.reload()
    page.get_by_text('下载原文').wait_for()
    page.locator('nav').get_by_text('社区').click()
    page.get_by_text('下载榜', exact=True).click()
    page.locator('main').get_by_text('sample', exact=True).first.wait_for()
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory(dir=ROOT) as folder, socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        env = {'REGISTRY_DATABASE_URL': f'sqlite:///{folder}/demo.sqlite',
                   'REGISTRY_OPEN_SIGNUP': '1', 'REGISTRY_REQUIRE_REVIEW': '1', 'REGISTRY_ADMIN_TOKEN': 'browser-test'}
        cmd = [sys.executable, '-B', '-m', 'uvicorn', 'registry.backend.main:app',
               '--fd', str(sock.fileno()), '--log-level', 'warning']
        with subprocess.Popen(cmd, env=env, cwd=ROOT.parent, pass_fds=[sock.fileno()]) as proc:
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
