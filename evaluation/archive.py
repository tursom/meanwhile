"""Atomic L1 archives under a trusted, private runs directory.

The manifest anchors the three input files: ``sha256`` maps filenames to
digests and ``sources_sha256`` covers the set. Assessments are independent.
"""

import errno
import hashlib
import json
import math
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path


_SOURCES = ("events.jsonl", "observations.jsonl", "evidence.jsonl")


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise ValueError("invalid archive identifier")
    return value


def _directory(path: Path) -> None:
    if ".." in path.parts or path.resolve(strict=True) != path.absolute() or not path.is_dir():
        raise ValueError(f"unsafe archive directory: {path}")


@contextmanager
def _stage(target: Path):
    _directory(target.parent)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".pending-") as tmp:
        stage = Path(tmp)
        yield stage
        # POSIX rename can replace an empty directory. Published directories
        # are always nonempty, so concurrent publishers cannot replace a winner.
        if os.path.lexists(target):
            raise FileExistsError(target)
        try:
            stage.rename(target)
        except OSError as exc:
            if exc.errno == errno.ENOTEMPTY:
                raise FileExistsError(target) from exc
            raise


def _write(path: Path, rows: list[dict]) -> bytes:
    digest = hashlib.sha256()
    with path.open("xb") as stream:
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("expected a JSON object")
            text = json.dumps(row, ensure_ascii=False, allow_nan=False, sort_keys=True,
                              separators=(",", ":"))
            line = (text + "\n").encode("utf-8")
            stream.write(line)
            digest.update(line)
    path.chmod(0o400)
    return digest.digest()


def _hashes(digests: dict[str, bytes]) -> dict:
    combined = hashlib.sha256()
    for name, digest in sorted(digests.items()):
        combined.update(name.encode("utf-8") + b"\0" + digest)
    return {"sha256": {name: digest.hex() for name, digest in digests.items()},
            "sources_sha256": combined.hexdigest()}


def run_path(root: Path, run_id: str) -> Path:
    return root / _identifier(run_id)


def seal(root: Path, manifest: dict, events: list[dict], observations: list[dict],
         evidence: list[dict]) -> Path:
    run = run_path(root, manifest.get("run_id"))
    with _stage(run) as stage:
        digests = {name: _write(stage / name, rows)
                   for name, rows in zip(_SOURCES, (events, observations, evidence))}
        _write(stage / "manifest.json", [{**manifest, **_hashes(digests)}])
        (stage / "assessments").mkdir(mode=0o700)
    return run


def _read(path: Path) -> bytes:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"not a regular archive file: {path.name}")
    return path.read_bytes()


def _object(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _decode(raw: bytes) -> dict:
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                     parse_constant=_finite, parse_float=_finite)
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    return obj


def read_object(path: Path) -> dict:
    return _decode(_read(path))


def _verified(run: Path) -> tuple[dict, dict[str, bytes]]:
    _identifier(run.name)
    _directory(run)
    manifest = read_object(run / "manifest.json")
    if manifest.get("run_id") != run.name:
        raise ValueError("run_id mismatch")
    sources = {name: _read(run / name) for name in _SOURCES}
    hashes = _hashes({name: hashlib.sha256(raw).digest() for name, raw in sources.items()})
    for key, expected in hashes.items():
        if manifest.get(key) != expected:
            raise ValueError(f"archive digest mismatch: {key}")
    return manifest, sources


def _records(raw: bytes) -> list[dict]:
    if b"\r" in raw or (raw and not raw.endswith(b"\n")):
        raise ValueError("expected LF-terminated JSONL")
    return [_decode(line) for line in raw.splitlines()]


def read_records(path: Path) -> list[dict]:
    return _records(_read(path))


def load(run: Path) -> tuple[dict, list[dict], list[dict], list[dict]]:
    manifest, sources = _verified(run)
    # Parse exactly the bytes verified above, without reopening any source.
    return manifest, *(_records(sources[name]) for name in _SOURCES)


def save_assessment(run: Path, assessment_id: str, assertions: list[dict], summary: dict) -> Path:
    target = run / "assessments" / _identifier(assessment_id)
    _verified(run)
    with _stage(target) as stage:
        _write(stage / "assertions.jsonl", assertions)
        _write(stage / "summary.json", [summary])
    return target
