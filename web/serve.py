"""Run Studio from this checkout, including when the server is installed."""
from pathlib import Path

from fastapi import FastAPI

from meanwhile.cli import serve


ROOT = Path(__file__).resolve().parents[1]


def mount_studio(app: FastAPI) -> FastAPI:
    app.mount('/', serve.studio_files(ROOT / 'web/dist'))
    return app


def main(argv=None) -> int:
    return serve.main(argv, checkout=ROOT)


if __name__ == '__main__':
    raise SystemExit(main())
