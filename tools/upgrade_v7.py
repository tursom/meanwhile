"""Offline, one-slot v6 -> v7 migration. Stop all writers before using --apply."""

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


TOOLS = Path(__file__).resolve().parent
ENGINE = TOOLS.parent / 'engine'
SLOTS = TOOLS.parent / 'saves'
VENV = ENGINE / '.venv' / 'bin' / 'python'
if __name__ == '__main__' and sys.prefix == sys.base_prefix and VENV.is_file():
    os.execv(VENV, [str(VENV), '-B', *sys.argv])
sys.path[:0] = [str(TOOLS), str(ENGINE)]

import archive
import blocks
import cas
import timeline as tree
import type_modules
from contracts import RULES
from convert_v7 import convert_frame, convert_record, record_path
from state import normalize, require


def _restore(chain):
    # Verify the original JSON, without passing a v6 keyframe to the v7 reader.
    frame = chain[-1][3]
    require(type(frame.get('step')) is int and frame['step'] == chain[-1][2], '旧关键帧步数不一致')
    for _, _, step, delta in reversed(chain[:-1]):
        tree._restore(frame, step, delta)
        tree._verify(delta, frame)
    return frame


def _records(items):
    """Include indexes and simulation-only records, in CAS key order."""
    digest = hashlib.sha256()
    for key, value in items:
        digest.update(tree._json([key, value]).encode())
    return digest.digest()


def _snapshot(state):
    # The normal digest sorts object keys, but event registration order matters.
    return tree._digest([state, list(state['graph']['events'])])


def _convert_root(source, dest, root, story, types):
    # Read the original tree, not the staged copy: packing an ancestor could
    # otherwise silently replace a missing object with the same digest.
    original = dict(source.items(root))
    require('definitions' in original, '缺少定义分块')
    require(type_modules.digest(original['definitions']) == types, '旧定义分块摘要不符')
    records = {}
    for path, value in original.items():
        target = record_path(path)
        require(target not in records, 'CAS 记录改名冲突')
        records[target] = convert_record(path, value, story)
        require(records[target] is not None, '转换不能删除 CAS 记录')
    removed = dict.fromkeys(original.keys() - records.keys())
    new_root = dest.update(root, records | removed)
    return types, new_root, type_modules.digest(records['definitions']), _records(sorted(records.items()))


def _convert(source, dest, frame, roots):
    require(type(frame.get('schema_version')) is int and frame['schema_version'] == 6,
            '只支持全档 v6 快照')
    if blocks.ROOT not in frame:
        convert_frame(frame)
        state = normalize(frame)
        hot = blocks.pack(dest.db, state)
        return hot, _records(dest.items(hot[blocks.ROOT])), _snapshot(state)

    # Repacking View.full() loses pulse stamps, serial gaps and simulation records.
    root, story = frame[blocks.ROOT], frame['story_id']
    key = (root, story)
    if key not in roots:
        roots[key] = _convert_root(source, dest, root, story, frame.get('$types'))
    old_types, new_root, new_types, signature = roots[key]
    require(frame.get('$types') == old_types, '旧定义分块摘要不符')
    convert_frame(frame)
    frame[blocks.ROOT], frame['$types'] = new_root, new_types
    return frame, signature, _snapshot(blocks.View(dest.db, frame).full())


def _payload(db, parent, hot):
    # _append allocates IDs and moves branch heads. Use its delta primitives
    # against the actual parent instead, even across interleaved branches.
    previous = tree._materialize(tree._chain(db, parent))
    patch = tree._changes(previous, hot)
    result = tree._digest(hot)
    return {tree.MARKER: tree.DELTA, 'parent': parent, 'patch': patch, 'result': result,
            'sha256': tree._digest([parent, patch, result])}


def _rewrite(source, dest, identity):
    dest.execute('PRAGMA foreign_keys=ON')
    dest.execute('BEGIN IMMEDIATE')
    cas.schema(dest)
    dest.execute('CREATE TABLE IF NOT EXISTS summaries (id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
    dest.execute('CREATE INDEX IF NOT EXISTS parent_nodes ON nodes(parent_id)')
    tree.create_auxiliary_tables(dest)
    dest.execute('DELETE FROM summaries')
    dest.execute('CREATE TABLE IF NOT EXISTS save_identity (id TEXT PRIMARY KEY)')
    if not dest.execute('SELECT 1 FROM save_identity').fetchone():
        dest.execute('INSERT INTO save_identity VALUES (?)', (identity,))
    forks = {r[0] for r in source.execute('SELECT parent_id FROM nodes GROUP BY parent_id HAVING count(*)>1')}
    original, staged = cas.Store(source), cas.Store(dest)
    expected, roots = {}, {}
    for node, parent, step in source.execute('SELECT id,parent_id,step FROM nodes ORDER BY id'):
        try:
            phase = '旧帧或增量校验'
            chain = tree._chain(source, node)
            old = _restore(chain)
            phase = 'CAS 校验或转换' if blocks.ROOT in old else '完整快照转换'
            frame, records, snapshot = _convert(original, staged, old, roots)
            phase = '新帧写入'
            # Keep promoted branch points, including branches with no children yet.
            delta = len(chain) > 1 and step % tree.INTERVAL and node not in forks
            payload = _payload(dest, parent, frame) if delta else frame
            tree._promote(dest, node, payload)
            tree._summarize(dest, node, frame)
            expected[node] = tree._digest(frame), records, snapshot, tree._digest(tree.summary(dest, node))
        except Exception as exc:
            # A converter or validator exception may include private record paths.
            raise ValueError(f'节点 {node} {phase}失败') from exc
    dest.execute(f'PRAGMA user_version={tree.DB_VERSION}')
    return expected


def _metadata(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result = {name: list(db.execute(f'SELECT * FROM {name} ORDER BY 1')) if name in tables else []
              for name in ('branches', 'tags', 'active', 'branch_revisions', 'turn_receipts')}
    result['nodes'] = list(db.execute('SELECT id,parent_id,step FROM nodes ORDER BY id'))
    require(result['nodes'] and result['nodes'][0][0] == 0, '缺少起点')
    ids = list(db.execute('SELECT id FROM save_identity')) if 'save_identity' in tables else []
    require(not ids or (len(ids) == 1 and ids[0][0]), '存档身份无效或不唯一')
    # Legacy v2 position() hashed the exact node-zero text, including whitespace.
    result['identity'] = ids[0][0] if ids else tree._digest(
        db.execute('SELECT snapshot FROM nodes WHERE id=0').fetchone()[0])
    return result


def _readonly(path):
    return closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True, timeout=0))


def _verify_db(db, metadata, expected=None):
    archive._check(db)
    require(_metadata(db) == metadata, '存档元信息或节点树变化')
    for name in ('branch_revisions', 'turn_receipts'):
        db.execute(f'SELECT 1 FROM {name} LIMIT 0')
    require(db.execute('SELECT id FROM save_identity').fetchall() == [(metadata['identity'],)], '存档身份不符')
    require(db.execute('SELECT count(*) FROM summaries').fetchone()[0] == len(metadata['nodes']), '摘要数不符')
    store, roots = cas.Store(db), {}
    for node, _, _ in metadata['nodes']:
        try:
            view = tree.reader(db, node)
            root = view.hot[blocks.ROOT]
            if root not in roots:
                roots[root] = _records(store.items(root))
            state = view.full()
            summary = tree.summary(db, node)
            if expected is not None:
                actual = tree._digest(view.hot), roots[root], _snapshot(state), tree._digest(summary)
                require(actual == expected[node], '快照、事件顺序、分块或摘要不一致')
        except Exception as exc:
            raise ValueError(f'节点 {node} 回读失败') from exc


def _verify(path, metadata, expected):
    require(archive.existing(path) == path, '目标不是热档')
    with _readonly(path) as db:
        _verify_db(db, metadata, expected)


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
    backup = path.with_name(f'{path.name}.v6-{staged.parent.name}.bak')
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
    version, = source.execute('PRAGMA user_version').fetchone()
    require(version in (2, tree.DB_VERSION), '不支持的数据库格式')
    if version == 2:
        # archive._check only understands v7 databases.
        require(source.execute('PRAGMA integrity_check').fetchone() == ('ok',)
                and not source.execute('PRAGMA foreign_key_check').fetchone(), '存档完整性检查失败')
        require(source.execute('''SELECT 1 FROM active JOIN branches ON name=branch
                                  JOIN nodes ON nodes.id=head WHERE singleton=1''').fetchone(),
                '存档没有有效的当前节点')
        source.execute('SELECT name, node FROM tags LIMIT 0')
    metadata = _metadata(source)
    info = (f"{path.stem}：{len(metadata['nodes'])} 节点，{len(metadata['branches'])} 分支，"
            f"{len(metadata['tags'])} 标签")
    if version == tree.DB_VERSION:
        _verify_db(source, metadata)
        return info + '；已是 v7，未修改'
    with TemporaryDirectory(dir=path.parent if apply else None) as folder:
        staged = Path(folder) / 'stage.sqlite'
        stream.seek(0)
        with staged.open('xb') as file:
            shutil.copyfileobj(stream, file)
        staged.chmod(0o600)
        with closing(sqlite3.connect(staged)) as dest, dest:
            expected = _rewrite(source, dest, metadata['identity'])
        _verify(staged, metadata, expected)
        if not apply:
            return 'dry-run ' + info + '；v6 → v7 逐节点核验通过，未修改'
        backup = _publish(path, stream, stamp, staged, metadata, expected)
        return info + f'；v6 → v7 写后核验通过，备份：{backup.name}'


def upgrade(name, *, apply=False):
    require(RULES.version == 7 and tree.DB_VERSION == 3, '必须使用 v7 引擎')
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
    parser = argparse.ArgumentParser(description='离线升级单个热档 v6 → v7，默认仅在临时副本上演练。', allow_abbrev=False)
    parser.add_argument('name', metavar='档名')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='仅演练并核验（默认）')
    mode.add_argument('--apply', action='store_true', help='请先停服。备份并原子替换指定档，逐节点回读验证。')
    args = parser.parse_args(argv)
    try:
        print(upgrade(args.name, apply=args.apply))
    except OSError as exc:
        parser.exit(1, f'升级失败：{exc.strerror or "文件操作失败"}\n')
    except (ValueError, sqlite3.Error) as exc:
        parser.exit(1, f'升级失败：{exc}\n')


if __name__ == '__main__':
    main()
