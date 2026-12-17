"""Disposable v1 evaluation service for the legacy Go client.

Run with -m from the repository root. The child prefers admin/.venv/bin/python
and otherwise needs the legacy dependencies (including meanwhile_native and
httpx for conflict injection) in the invoking interpreter. Only the child loads
the v1 engine and its process-wide configuration. Each case has one serial
reader of observations for its game token. No observer routes are exposed.

This adapter targets the v1 JSON endpoints and their Idempotency-Replayed
header. It can observe a lost reply after a successful response, but cannot
prove settlement if the server itself dies before producing that response.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
from socket import socketpair
from subprocess import Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote

from meanwhile.server.testing import RunningServer


ROOT = Path(__file__).resolve().parents[2]
CLIENT = ROOT / 'client' / ('story.exe' if os.name == 'nt' else 'story')
MAIN = '/api/v1/saves/' + quote('测试档') + '/branches/main'


def snapshot(service, path=MAIN):
    body = dict(command='show', args=['--json'], structured=True)
    return service.call(path + '/query', body)['data']['snapshot']


class LegacyServer(RunningServer):
    def __init__(self, channel):
        self.channel = channel
        ready = self._read()
        super().__init__(ready['url'], ready['tokens'])

    def _read(self):
        line = self.channel.readline()
        if not line:
            raise ChildProcessError('legacy evaluation host disconnected')
        return json.loads(line)

    def drain(self):
        """Take observations since the last read, plus the current in-flight count."""
        self.channel.write(b'drain\n')
        self.channel.flush()
        return self._read()

    def create_save(self, story, seed, *, book=False):
        revision = self.call('/api/v1/stories', token='manage')['revision']
        self.call('/api/v1/saves/new', dict(name='测试档', story_id=story, seed=seed,
                  revision=revision, switch_to=True, answers={'gear': ['蓝皮书']} if book else {}), 'manage')


@contextmanager
def legacy_server(*, fault=None):
    if fault not in (None, 'conflict', 'lost'):
        raise ValueError('unknown evaluation fault')
    parent, child = socketpair()
    with parent, child, TemporaryDirectory() as directory:
        home = Path(directory).resolve()
        env = dict(HOME=str(home), PATH=os.defpath, STORY_DATA_DIR=str(home / 'data'),
                   STORY_MODE='single', STORY_SAVE_BACKEND='sqlite')
        python = ROOT / 'admin/.venv/bin/python'
        command = [python if python.is_file() else sys.executable, '-B', '-m', 'tools.guidance_host',
                   fault or 'none']
        parent.settimeout(30)
        with Popen(command, env=env, cwd=ROOT, stdin=child, stdout=child) as proc:
            child.close()
            try:
                with parent.makefile('rwb') as channel:
                    yield LegacyServer(channel)
            finally:
                parent.close()  # EOF releases serve() and Accounts even on a failed run.
                try:
                    proc.wait(timeout=10)
                except TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise
            if proc.returncode:
                raise ChildProcessError('legacy evaluation host failed')
