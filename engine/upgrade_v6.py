"""Offline, one-slot v5 -> v6 migration. Stop all writers before using --apply."""

import argparse
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent
SLOTS = ROOT.parent / 'saves'
VENV = ROOT / '.venv' / 'bin' / 'python'
if __name__ == '__main__' and sys.prefix == sys.base_prefix and VENV.is_file():
    os.execv(VENV, [str(VENV), '-B', *sys.argv])

import archive
import blocks
import cas
import timeline as tree
import type_modules
from contracts import RULES
from state import require
from type_modules import builtin_definitions


def _restore(chain):
    # Verify v5 JSON before the v6 frame reader can reject it or fill defaults.
    frame = chain[-1][3]
    require(type(frame.get('step')) is int and frame['step'] == chain[-1][2], '旧关键帧步数不一致')
    for _, _, step, delta in reversed(chain[:-1]):
        tree._restore(frame, step, delta)
        tree._verify(delta, frame)
    return frame


def _records(store, root, types_digest=None):
    """Compare all v5 records, including indexes and simulation-only data."""
    digest = hashlib.sha256()
    for key, value in store.items(root):
        if key == 'definitions':
            require(types_digest is not None and type_modules.digest(value) == types_digest, '定义分块冲突或不符')
            types_digest = None
            continue
        digest.update(tree._json([key, value]).encode())
    require(types_digest is None, '缺少定义分块')
    return digest.digest()


def _snapshot(state):
    # The normal digest sorts object keys, but event registration order matters.
    return tree._digest([state, list(state['graph']['events'])])


def _convert(source, dest, frame, definitions, types_digest):
    require(type(frame.get('schema_version')) is int and frame['schema_version'] == 5,
            '只支持全档 v5 快照')
    require(not {'definitions', 'components', '$types'}.intersection(frame)
            and not {'definitions', 'components'}.intersection(frame['turn']), 'v5 快照含 v6 字段')
    frame.update(schema_version=6, components={})
    frame['turn'].update(definitions={}, components={})
    if blocks.ROOT in frame:
        # Repacking View.full() would lose simulation keys, pulse stamps and serial gaps.
        root = frame[blocks.ROOT]
        records = _records(source, root)
        frame[blocks.ROOT] = dest.update(root, {'definitions': definitions})
        frame['$types'] = types_digest
    else:
        frame['definitions'] = definitions
        records = None
    return tree._digest(frame), records


def _payload(db, parent, hot):
    # _append allocates IDs and moves branch heads. Use its delta primitives
    # against the actual parent instead, even across interleaved branches.
    previous = tree._materialize(tree._chain(db, parent))
    patch = tree._changes(previous, hot)
    result = tree._digest(hot)
    return {tree.MARKER: tree.DELTA, 'parent': parent, 'patch': patch, 'result': result,
            'sha256': tree._digest([parent, patch, result])}


def _rewrite(source, dest):
    dest.execute('PRAGMA foreign_keys=ON')
    dest.execute('BEGIN IMMEDIATE')
    tree._indexes(dest)
    dest.execute('DELETE FROM summaries')
    if not dest.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='save_identity'").fetchone():
        # Old v2 identities are derived from the exact text of node zero.
        identity = tree.position(source, tree.active(source)[0])[2][0]
        dest.execute('CREATE TABLE save_identity (id TEXT PRIMARY KEY)')
        dest.execute('INSERT INTO save_identity VALUES (?)', (identity,))
    forks = {r[0] for r in source.execute('SELECT parent_id FROM nodes GROUP BY parent_id HAVING count(*)>1')}
    definitions = builtin_definitions()
    types_digest = type_modules.digest(definitions)
    original, staged = cas.Store(source), cas.Store(dest)
    expected = {}
    for node, parent, step in source.execute('SELECT id,parent_id,step FROM nodes ORDER BY id'):
        try:
            chain = tree._chain(source, node)
            frame = _restore(chain)
            signature = _convert(original, staged, frame, definitions, types_digest)
            state = tree._expand(dest, frame)
            # Keep promoted branch points, including branches with no children yet.
            delta = len(chain) > 1 and step % tree.INTERVAL and node not in forks
            payload = _payload(dest, parent, frame) if delta else frame
            tree._promote(dest, node, payload)
            tree._summarize(dest, node, frame)
            expected[node] = signature, _snapshot(state), tree._digest(tree.summary(dest, node))
        except Exception as exc:
            raise ValueError(f'节点 {node} 迁移失败：{exc}') from exc
    return expected


def _metadata(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result = {name: list(db.execute(f'SELECT * FROM {name} ORDER BY 1'))
              for name in ('branches', 'tags', 'active', 'branch_revisions', 'turn_receipts') if name in tables}
    result['nodes'] = list(db.execute('SELECT id,parent_id,step FROM nodes ORDER BY id'))
    result['identity'] = tree.position(db, tree.active(db)[0])[2][0]
    return result


def _readonly(path):
    return closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True, timeout=0))


def _verify(path, metadata, expected):
    require(archive.existing(path) == path, '目标不是热档')
    with _readonly(path) as db:
        archive._check(db)
        require(_metadata(db) == metadata, '存档元信息或节点树变化')
        require(db.execute('SELECT count(*) FROM summaries').fetchone()[0] == len(expected), '摘要数不符')
        definitions = builtin_definitions()
        types_digest = type_modules.digest(definitions)
        store = cas.Store(db)
        for node, (signature, snapshot, summary) in expected.items():
            try:
                frame = tree._materialize(tree._chain(db, node))
                records = None
                if blocks.ROOT in frame:
                    require(frame['$types'] == types_digest and 'definitions' not in frame, '热帧定义摘要不符')
                    records = _records(store, frame[blocks.ROOT], types_digest)
                state = tree._expand(db, frame)
                require(state['schema_version'] == 6 and state['definitions'] == definitions
                        and state['components'] == state['turn']['definitions'] == state['turn']['components'] == {},
                        'v6 注册表或组件初始化不符')
                require((tree._digest(frame), records) == signature and _snapshot(state) == snapshot,
                        '快照、事件顺序或分块内容不一致')
                require(tree._digest(tree.summary(db, node)) == summary, '摘要不一致')
            except Exception as exc:
                raise ValueError(f'节点 {node} 回读失败：{exc}') from exc


def _sync_dir(folder):
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(path, stream, stamp, staged, metadata, expected):
    with staged.open('rb') as file:
        os.fsync(file.fileno())
    pending = staged.with_suffix('.bak')
    with pending.open('x+b') as file:
        os.fchmod(file.fileno(), 0o600)
        stream.seek(0)
        shutil.copyfileobj(stream, file)
        file.flush()
        os.fsync(file.fileno())
        stream.seek(0)
        file.seek(0)
        require(hashlib.file_digest(stream, 'sha256').digest() == hashlib.file_digest(file, 'sha256').digest(),
                '备份回读校验失败')
    backup = path.with_name(f'{path.name}.v5-{staged.parent.name}.bak')
    os.link(pending, backup)  # Publish a complete backup without overwriting any file.
    pending.unlink()
    _sync_dir(path.parent)
    require(archive.existing(path) == path and archive._stamp(path) == stamp, '源档已变化')
    os.replace(staged, path)
    try:
        _sync_dir(path.parent)
        _verify(path, metadata, expected)
    except BaseException:
        # Retain the private backup even if a read-back fails after replacement.
        try:
            shutil.copyfile(backup, staged)
            staged.chmod(0o600)
            with staged.open('rb') as file:
                os.fsync(file.fileno())
        except OSError:  # No free space for an independent rollback copy.
            os.replace(backup, path)
        else:
            os.replace(staged, path)
        _sync_dir(path.parent)
        raise
    return backup


def _migrate(path, source, stream, stamp, apply):
    if not apply:
        source.execute('BEGIN')
    archive._check(source)
    metadata = _metadata(source)
    info = (f"{path.stem}：{len(metadata['nodes'])} 节点，{len(metadata['branches'])} 分支，"
            f"{len(metadata['tags'])} 标签")
    if _restore(tree._chain(source, 0)).get('schema_version') == 6:
        for node, _, _ in metadata['nodes']:
            tree.load(source, node)
        return info + '；已是 v6，未修改'
    with TemporaryDirectory(dir=path.parent if apply else None) as folder:
        staged = Path(folder) / 'stage.sqlite'
        stream.seek(0)
        with staged.open('xb') as file:
            shutil.copyfileobj(stream, file)
        staged.chmod(0o600)
        with closing(sqlite3.connect(staged)) as dest, dest:
            expected = _rewrite(source, dest)
        _verify(staged, metadata, expected)
        if not apply:
            return 'dry-run ' + info + '；v5 → v6 逐节点核验通过，未修改'
        backup = _publish(path, stream, stamp, staged, metadata, expected)
        return info + f'；v5 → v6 写后核验通过，备份：{backup}'


def upgrade(name, *, apply=False):
    require(RULES.version == 6, '必须使用 v6 引擎')
    require(re.fullmatch(r'[\w-][\w -]{0,47}', name) and not name.endswith(' '), '请显式指定有效档名')
    require(SLOTS.is_dir(), '存档目录不存在')
    path = SLOTS / f'{name}.sqlite'
    with archive.locked(SLOTS):
        require(archive.existing(path) == path, '请先解档再升级')
        stamp = archive._stamp(path)
        # Closing any descriptor of this inode releases POSIX SQLite locks.
        with path.open('rb') as stream:
            require(stream.read(20)[18:] == b'\x01\x01', '仅支持已合并日志的非 WAL 数据库')
            with (archive._exclusive(path) if apply else _readonly(path)) as source:
                return _migrate(path, source, stream, stamp, apply)


def main(argv=None):
    parser = argparse.ArgumentParser(description='离线升级单个热档 v5 → v6，默认仅在临时副本上演练。', allow_abbrev=False)
    parser.add_argument('name', metavar='档名')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='仅演练并核验（默认）')
    mode.add_argument('--apply', action='store_true', help='请先停服。备份并原子替换指定档，逐节点回读验证。')
    args = parser.parse_args(argv)
    try:
        print(upgrade(args.name, apply=args.apply))
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f'升级失败：{exc}\n')


if __name__ == '__main__':
    main()
