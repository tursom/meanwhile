"""Run the built Studio with the v2 server on a trusted local machine."""
import argparse
from getpass import getpass
from pathlib import Path

from fastapi import FastAPI
from starlette.staticfiles import StaticFiles
import uvicorn

from meanwhile.server import create_app


def mount_studio(app: FastAPI) -> FastAPI:
    dist = Path(__file__).resolve().parent / 'dist'
    if not (dist / 'index.html').is_file():
        raise RuntimeError('Build Studio with npm --prefix web run build')
    # Register last. A missing API route must never fall back to index.html.
    app.mount('/', StaticFiles(directory=dist, html=True))
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.home() / '.meanwhile-studio')
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--login', default='local')
    args = parser.parse_args()
    password = getpass('本次 Studio 服务的登录密码（12 至 256 字符）：')
    if not 12 <= len(password) <= 256 or not password.strip() or not args.login.strip():
        parser.error('请提供非空账号和 12 至 256 字符的密码')
    app = create_app(root=args.root, mode='multi', users={args.login: password})
    uvicorn.run(mount_studio(app), host='127.0.0.1', port=args.port, proxy_headers=False)


if __name__ == '__main__':
    main()
