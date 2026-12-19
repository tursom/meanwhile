"""Run the password-protected local Studio and HTTP API on 127.0.0.1 (one process)."""
import argparse
import getpass
from pathlib import Path

from starlette.staticfiles import StaticFiles
import uvicorn

from meanwhile import resources
from meanwhile.server import create_app
from meanwhile.server.account_secrets import valid_password


def studio_files(dist: Path) -> StaticFiles:
    if not (dist / 'index.html').is_file():
        raise RuntimeError('Studio not found. Reinstall meanwhile-server, build from source with '
                           'npm --prefix web run build, or use --api-only.')
    return StaticFiles(directory=dist, html=True)


def main(argv=None, *, checkout: Path | None = None) -> int:
    parser = argparse.ArgumentParser(prog='meanwhile serve' if checkout is None else 'python -m web.serve',
                                     description=__doc__)
    parser.add_argument('--api-only', action='store_true', help='serve the API without Studio files')
    parser.add_argument('--port', type=int, default=8766, help='loopback port (default: %(default)s)')
    parser.add_argument('--root', type=Path, default=Path.home() / '.meanwhile-studio',
                        help='private server data directory (default: ~/.meanwhile-studio)')
    parser.add_argument('--login', default='local', help='login name (default: %(default)s); password prompted at startup')
    parser.add_argument('--packs', type=Path, default=checkout / 'packs' if checkout is not None else None,
                        help='use this directory instead of the built-in blueprints')
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('port must be between 0 and 65535')
    if not args.login.strip():
        parser.error('请提供非空账号')
    studio = None
    if not args.api_only:
        dist = checkout / 'web/dist' if checkout is not None else resources.studio_dir()
        try:
            studio = studio_files(dist)
        except RuntimeError as exc:
            parser.error(str(exc))

    try:
        password = getpass.getpass('本次服务的登录密码（12 至 256 字符）：')
    except EOFError:
        parser.error('需要输入本次服务的登录密码')
    if not valid_password(password):
        parser.error('请提供 12 至 256 字符的非空密码')

    app = create_app(root=args.root, mode='multi', users={args.login: password}, packs=args.packs)
    if studio is not None:
        # Register last. A missing API route must never fall back to index.html.
        app.mount('/', studio)
    uvicorn.run(app, host='127.0.0.1', port=args.port, workers=1, proxy_headers=False)
    return 0
