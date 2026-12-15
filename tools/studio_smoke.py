"""Run the browser workflow against a temporary database and a random loopback port."""

import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for key in list(os.environ):
    if key.startswith('STORY_'):
        del os.environ[key]

from story_server.main import create_app
from story_server.service import bridge, story


def main():
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        story.SLOTS = Path(tmp)
        story.ACTIVE = story.SLOTS / 'CURRENT'
        bridge.create_new_save('实验', 'herbalist')
        bridge.create_new_save('城市', 'tide', switch_to=False)
        bridge.create_new_save('矿区', 'pilbara', seed=0, switch_to=False)
        bridge.create_new_save('钟声', 'chime', seed=0, switch_to=False)
        sock.bind(('127.0.0.1', 0))
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level='warning'))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.01)
            else:
                raise RuntimeError('测试服务未启动')
            subprocess.run(['node', ROOT / 'admin/frontend/studio-smoke.cjs',
                            f'http://127.0.0.1:{sock.getsockname()[1]}'], check=True, timeout=90)
        finally:
            server.should_exit = True
            thread.join(4)


if __name__ == '__main__':
    main()
