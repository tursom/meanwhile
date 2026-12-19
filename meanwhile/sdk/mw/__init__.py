"""Python adapter to the standalone Rust MW authoring tools."""
from __future__ import annotations

from collections.abc import Sequence
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sysconfig
from typing import TYPE_CHECKING

from meanwhile.contracts import CompiledSummary

if TYPE_CHECKING:
    from .. import Blueprint

__all__ = ['MwError', 'parse_mw', 'compile_mw']


class MwError(ValueError):
    def __init__(self, filename: str, span: dict, message: str):
        self.filename = filename
        self.line, self.col = span['line'], span['col']
        self.start, self.end = span['start'], span['end']
        self.message = message
        super().__init__(f'{filename}:{self.line}:{self.col}: {message}')


class Document(dict):
    """Only the public blueprint is serialized when passed to a world store."""
    def __init__(self, filename: str, data: dict):
        super().__init__(data['doc'])
        self.filename = filename
        self.source_files = data.get('source_files')
        self.locations = data['locations']
        self.external_calls = data['external_calls']
        self.validation_actions = data['validation_actions']


def executable() -> str:
    local = Path(sysconfig.get_path('scripts')) / ('mwc.exe' if os.name == 'nt' else 'mwc')
    if local.is_file():
        return str(local)
    found = shutil.which('mwc')
    if not found:
        raise FileNotFoundError('mwc not installed; run cargo install --locked --path native/v2/crates/compiler --bin mwc')
    return found


def _invoke(op: str, inputs: list[tuple[str, dict]]) -> list[dict]:
    # One process per batch, not one per source. JSON lines keep arbitrary source
    # text off the command line and metadata outside the public wire document.
    payload = b''.join(json.dumps(data, ensure_ascii=False, allow_nan=False).encode() + b'\n'
                       for _, data in inputs)
    result = subprocess.run([executable(), '--sdk', op], input=payload, capture_output=True)
    if result.returncode:
        try:
            index, diagnostic = json.loads(result.stderr)
            filename, data = inputs[index]
            span = diagnostic['span']
            files = data.get('source_files', [])
            # mwc omits file zero (the manifest or a standalone source).
            file_id = span.get('file', 0)
            if 0 <= file_id < len(files):
                filename = files[file_id]
            raise MwError(diagnostic.get('filename') or filename, span, diagnostic['message'])
        except (json.JSONDecodeError, IndexError, KeyError, TypeError) as exc:
            raise RuntimeError(f'mwc failed ({result.returncode}): {result.stderr.decode(errors="replace")}') from exc
    return [json.loads(line) for line in result.stdout.splitlines()]


def _dependency(doc: dict) -> tuple[str, dict]:
    if isinstance(doc, Document):
        data = dict(doc=doc, locations=doc.locations, external_calls=doc.external_calls,
                    validation_actions=doc.validation_actions)
        if doc.source_files is not None:
            data['source_files'] = doc.source_files
        return doc.filename, data
    return '<blueprint>', {'doc': doc}


def check_calls(docs: list[dict]) -> None:
    if any(isinstance(d, Document) and d.external_calls for d in docs):
        _invoke('calls', [_dependency(d) for d in docs])


def _packs(root: Path, command: str, *options: str):
    result = subprocess.run([executable(), command, '--packs', root.absolute(), *options], capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors='replace').strip())
    return json.loads(result.stdout)


def read_packs(root: Path) -> list[dict]:
    return _packs(root, 'export') if root.exists() else []


def _path_input(path: Path, packages: dict[str, Path]) -> dict:
    # Only identify package boundaries here. mwc validates and snapshots all members.
    mode = path.lstat().st_mode
    if stat.S_ISDIR(mode):
        directory = path
    elif path.name == 'pack.toml' or (
            (path.suffix == '.mw' or path.name == 'blueprint.yaml')
            and (path.parent / 'pack.toml').exists(follow_symlinks=False)):
        directory = path.parent
    else:
        if not stat.S_ISREG(mode):
            raise ValueError(f'{path}: not a regular file')
        return dict(source=path.read_text(encoding='utf8'), format=path.suffix[1:])

    key = os.path.abspath(directory)
    if key in packages:
        raise ValueError(f'{path} and {packages[key]} refer to the same package; pass each package only once')
    packages[key] = path
    return dict(package_path=str(path.absolute()))


def read_documents(paths: Sequence[Path]) -> list[dict]:
    """Read one document per explicit package path or standalone file, in input order."""
    if not paths:
        return []
    packages = {}
    inputs = [(str(p), _path_input(p, packages)) for p in paths]
    return [Document(name, data) if 'package_path' in request or request['format'] == 'mw' else data['doc']
            for (name, request), data in zip(inputs, _invoke('parse', inputs), strict=True)]


def compile_packs(root: Path) -> CompiledSummary:
    return CompiledSummary.model_validate(_packs(root, 'check', '--summary'))


def parse_mw(source: str, *, filename: str = '<mw>') -> Document:
    """Lower one source buffer without running semantic compilation."""
    data, = _invoke('parse', [(filename, dict(source=source, format='mw'))])
    return Document(filename, data)


def compile_mw(source: str, *, filename: str = '<mw>',
               dependencies: Sequence[Blueprint | dict] = ()) -> CompiledSummary:
    """Check the complete dependency set, including unused component actions."""
    from .. import Blueprint

    inputs = [_dependency(d.document() if isinstance(d, Blueprint) else d) for d in dependencies]
    inputs.append((filename, dict(source=source, format='mw')))
    summary, = _invoke('compile', inputs)
    return CompiledSummary.model_validate(summary)
