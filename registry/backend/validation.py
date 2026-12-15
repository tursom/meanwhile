import hashlib
import json
import subprocess
import sys
from pathlib import Path
from threading import BoundedSemaphore

from fastapi import HTTPException
from sqlalchemy import select

from .db import Blob, Release

MAX_BYTES = 2 << 20
MAX_PACKAGES = 64
MAX_TOTAL = 16 << 20
workers = BoundedSemaphore(2)


def sha(data: bytes):
    return hashlib.sha256(data).hexdigest()


def check_size(raw):
    if len(raw.encode()) > MAX_BYTES:
        raise HTTPException(413, '单包原文超过 2 MiB')


def validate(**payload):
    if not workers.acquire(timeout=3):
        raise HTTPException(503, '校验队列已满，请稍后重试')
    try:
        proc = subprocess.run(
            [sys.executable, '-I', '-B', str(Path(__file__).with_name('worker.py'))],
            input=json.dumps(payload, ensure_ascii=False).encode(), env={}, cwd='/',
            stdout=subprocess.PIPE, timeout=12, check=False,
        )
        if proc.returncode:
            raise HTTPException(503, '校验进程不可用或超出资源限制')
        result = json.loads(proc.stdout)
        if 'error' in result:
            raise HTTPException(422, result['error'])
        return result
    except subprocess.TimeoutExpired:
        raise HTTPException(422, '校验超时')
    finally:
        workers.release()


def lookup(session, namespace, name, version):
    return session.scalar(select(Release).filter_by(namespace=namespace, name=name, version=version))


def pinned(session, name, pin):
    from .policy import is_visible
    row = lookup(session, pin['namespace'], name, pin['version'])
    if not row or not is_visible(session, row):
        raise HTTPException(422, f'依赖未发布或不可安装：{pin["namespace"]}/{name}@{pin["version"]}')
    if row.sha256 != pin['sha256']:
        raise HTTPException(422, f'依赖原文摘要不符：{name}')
    return row


def closure(session, requires, size):
    todo = [(key, pin, '') for key, pin in requires.items()]
    seen, paths, raw = {}, {}, {}
    while todo:
        name, pin, prefix = todo.pop()
        path = f'{prefix}{pin["namespace"]}/{name}@{pin["version"]}'
        if name in seen:
            if seen[name] != pin:
                raise HTTPException(422, f'依赖冲突：{paths[name]} 和 {path}')
            continue
        row = pinned(session, name, pin)
        size += row.document['size']
        if size > MAX_TOTAL or len(seen) + 2 > MAX_PACKAGES:
            raise HTTPException(422, '依赖闭包超过 64 包或 16 MiB')
        data = session.get(Blob, row.sha256).raw
        if sha(data) != row.sha256:
            raise HTTPException(503, '站内依赖原文损坏')
        raw[name] = data.decode()
        seen[name], paths[name] = pin, path
        todo.extend((k, v, path + ' → ') for k, v in row.document['requires'].items())
    return raw
