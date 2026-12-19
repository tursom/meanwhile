"""Filesystem roots for the installed wheel or a source checkout, never the cwd."""
from pathlib import Path


_HERE = Path(__file__).resolve().parent


def _resource(name: str, source: str) -> Path:
    bundled = _HERE / name
    checkout = _HERE.parents[1]
    if not bundled.is_dir() and (checkout / 'pyproject.toml').is_file():
        return checkout / source
    return bundled


def packs_dir() -> Path:
    return _resource('packs', 'packs')


def studio_dir() -> Path:
    return _resource('studio', 'web/dist')
