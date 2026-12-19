"""Python adapter to the standalone Rust MW authoring tools."""
from __future__ import annotations

from collections.abc import Sequence
import json
import os
from pathlib import Path
import shutil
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
            raise MwError(inputs[index][0], **diagnostic)
        except (json.JSONDecodeError, IndexError, TypeError) as exc:
            raise RuntimeError(f'mwc failed ({result.returncode}): {result.stderr.decode(errors="replace")}') from exc
    return [json.loads(line) for line in result.stdout.splitlines()]


def _dependency(doc: dict) -> tuple[str, dict]:
    if isinstance(doc, Document):
        return doc.filename, dict(doc=doc, locations=doc.locations, external_calls=doc.external_calls,
                                  validation_actions=doc.validation_actions)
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


def read_documents(paths: Sequence[Path]) -> list[dict]:
    """Parse selected files together while retaining MW metadata for later checking."""
    if not paths:
        return []
    inputs = [(str(p), dict(source=p.read_text(encoding='utf8'), format=p.suffix[1:])) for p in paths]
    return [Document(str(p), data) if p.suffix == '.mw' else data['doc']
            for p, data in zip(paths, _invoke('parse', inputs), strict=True)]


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
