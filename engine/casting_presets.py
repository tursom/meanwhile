"""Machine-local casting presets shared by the CLI and Admin."""

from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import re
import secrets
import stat

import casting as casting_engine
import local_files as files


FILE = 'casting-presets.json'
LOCK = '.casting-presets.lock'
MAX_BYTES = 4 * 1024 * 1024


class PresetConflict(ValueError):
    pass


def _name(name):
    if not isinstance(name, str) or not re.fullmatch(r'[\w-][\w -]{0,47}', name) or name.endswith(' '):
        raise ValueError('选角预设名限 1 至 48 个字，可用文字、数字、下划线、短横线和内部空格')
    return name


def _validate(data):
    if not isinstance(data, dict):
        raise ValueError('选角配置必须是对象')
    return casting_engine.validate(data)


@contextmanager
def _directory(slots, *, create=False):
    with ExitStack() as stack:
        try:
            if create:
                Path(slots).mkdir(mode=0o700, exist_ok=True)
            folder = stack.enter_context(files.directory(slots))
        except FileNotFoundError:
            if create:
                raise
            folder = None
        except OSError as exc:
            raise ValueError('选角预设目录不可用或为符号链接') from exc
        yield folder


def _open(folder, name, flags):
    try:
        fd = files.open_file(folder, name, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ValueError(f'{name} 不可用或为符号链接') from exc
    info = os.fstat(fd)
    # An atomic replacement can unlink a reader's already-open snapshot.
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        os.close(fd)
        raise ValueError(f'{name} 必须是独立的普通文件')
    return fd


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('选角预设文件包含重复键')
    return result


def _read(folder):
    try:
        fd = _open(folder, FILE, os.O_RDONLY)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('选角预设文件超过 4 MiB')
    try:
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f'选角预设文件解析失败：{exc}') from exc
    if not isinstance(data, dict):
        raise ValueError('选角预设文件必须是对象')
    return {_name(name): _validate(value) for name, value in data.items()}


def _write(folder, presets):
    raw = json.dumps(presets, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(raw) > MAX_BYTES:
        raise ValueError('选角预设文件超过 4 MiB')
    tmp = f'.casting-{secrets.token_hex(16)}'
    fd = files.open_file(folder, tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        files.replace(folder, tmp, FILE)
    except BaseException:
        files.unlink(folder, tmp)
        raise
    files.sync_directory(folder)


@contextmanager
def _edit(slots):
    # The CLI may already hold archive.locked(slots). Lock a separate, stable
    # inode, not the directory or the JSON file replaced on each write.
    with _directory(slots, create=True) as folder:
        try:
            fd = _open(folder, LOCK, os.O_RDWR | os.O_CREAT)
        except FileNotFoundError:
            # macOS can return ENOENT when another writer wins the O_CREAT race.
            fd = _open(folder, LOCK, os.O_RDWR)
        with os.fdopen(fd, 'r+b') as lock:
            files.lock_file(lock)
            presets = _read(folder)
            yield presets
            _write(folder, presets)


def list_presets(slots) -> dict[str, dict]:
    with _directory(slots) as folder:
        return {} if folder is None else _read(folder)


def get(slots, name) -> dict:
    _name(name)
    try:
        return list_presets(slots)[name]
    except KeyError as exc:
        raise FileNotFoundError(f'选角预设不存在：{name}') from exc


def save(slots, name, casting, overwrite=False) -> dict[str, dict]:
    _name(name)
    if not isinstance(overwrite, bool):
        raise ValueError('overwrite 必须是布尔值')
    clean = _validate(casting)
    with _edit(slots) as presets:
        if name in presets and not overwrite:
            raise PresetConflict(f'选角预设已存在：{name}')
        presets[name] = clean
    return presets


def delete(slots, name) -> dict[str, dict]:
    _name(name)
    with _edit(slots) as presets:
        if name not in presets:
            raise FileNotFoundError(f'选角预设不存在：{name}')
        del presets[name]
    return presets
