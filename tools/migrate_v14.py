"""Offline v13/10 -> v14/11 migration. Run with PYTHONPATH=engine; see engine/TIMELINE.md."""

import argparse
from compression import zstd
from contextlib import closing, ExitStack
import hashlib
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import archive
import blocks
import story
import timeline
from state import require


UNCHANGED = ('branches', 'tags', 'active', 'save_identity', 'branch_revisions',
             'turn_receipts', 'summaries', 'cas_objects')


def upgraded(db, node):
    # _materialize intentionally rejects v13. Use the same bounded decoder and
    # verify the OLD result before adding fields or signing a new delta.
    chain = timeline._chain(db, node)
    hot = chain[-1][3]
    require(type(hot.get('schema_version')) is int and hot['schema_version'] == 13
            and 'evolution' not in hot, f'node {node}: expected a v13 keyframe')
    for _, _, step, delta in reversed(chain[:-1]):
        require(not {'schema_version', 'evolution'} & delta['patch'].keys(),
                f'node {node}: unexpected format change in delta')
        timeline._restore(hot, step, delta)
    if len(chain) > 1:
        timeline._verify(chain[0][3], hot)
    hot.update(schema_version=14, evolution={})
    timeline._frame(hot, chain[0][2])
    if len(chain) == 1:
        return hot, hot
    # Both changes are constant down the entire parent chain. Preserve the
    # original patch (including iteration order) and keyframe placement.
    delta = chain[0][3]
    delta['result'] = timeline._digest(hot)
    delta['sha256'] = timeline._digest([delta['parent'], delta['patch'], delta['result']])
    return hot, delta


def check_source(db):
    require(db.execute('PRAGMA user_version').fetchone() == (10,), 'expected SQLite user_version=10')
    require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
            and not db.execute('PRAGMA foreign_key_check').fetchone(), 'source integrity check failed')
    objects = db.execute("SELECT type,name FROM sqlite_master WHERE type != 'index' AND name NOT GLOB 'sqlite_stat[1-4]'")
    require(set(objects) == {('table', name) for name in ('nodes', *UNCHANGED)}, 'unexpected source schema')
    identity = db.execute('SELECT id FROM save_identity').fetchall()
    require(len(identity) == 1 and identity[0][0] and timeline.active(db), 'invalid identity or active branch')


def convert(source, path):
    with closing(sqlite3.connect(path)) as dest, dest:
        source.backup(dest)
        dest.execute('BEGIN IMMEDIATE')
        for node, in source.execute('SELECT id FROM nodes ORDER BY id'):
            _, payload = upgraded(source, node)
            dest.execute('UPDATE nodes SET snapshot=? WHERE id=?', (timeline._json(payload), node))
        dest.execute('PRAGMA user_version=11')
    archive.existing(path)


def verify(source, dest):
    archive._check(dest)
    schema = 'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name'
    require(list(source.execute(schema)) == list(dest.execute(schema)), 'changed SQLite schema')
    for table in UNCHANGED:
        sql = f'SELECT * FROM {table} ORDER BY 1'
        require(all(a == b for a, b in zip(source.execute(sql), dest.execute(sql), strict=True)),
                f'changed table: {table}')
    rows = source.execute('SELECT id,parent_id,step FROM nodes ORDER BY id')
    actual = timeline._forward(dest, dest.execute(timeline._ROWS + 'ORDER BY n.id'))
    count = 0
    with closing(sqlite3.connect(':memory:')) as summaries:
        summaries.execute('CREATE TABLE summaries (id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
        for meta, (row, hot) in zip(rows, actual, strict=True):
            node = meta[0]
            expected, payload = upgraded(source, node)
            require(meta == row[:3] and row[3] == timeline._json(payload)
                    and timeline._json(hot) == timeline._json(expected), f'node {node}: replay mismatch')
            view = blocks.View(dest, hot)
            # full() omits some indices and simulation-only objects.
            for _ in view.store.items(view.root):
                pass
            require(view.full()['evolution'] == {}, f'node {node}: unexpected evolution state')
            timeline._summarize(summaries, node, hot)
            require(timeline.summary(summaries, node) == timeline.summary(dest, node),
                    f'node {node}: summary mismatch')
            summaries.execute('DELETE FROM summaries')
            count += 1
    require(count == dest.execute('SELECT count(*) FROM summaries').fetchone()[0], 'extra summaries')
    return count


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def check_header(path):
    with path.open('rb') as stream:
        header = stream.read(20)
    require(header.startswith(b'SQLite format 3\0') and header[18:] == b'\x01\x01',
            'expected standalone rollback-journal SQLite')


def unpack(path, raw):
    if path.suffix == '.zst':
        with raw.open('xb') as output:
            digest = archive._decode(path, output)
        require(checksum(raw) == digest, 'archive readback mismatch')
        path = raw
    check_header(path)
    return path


def process(before, after, checking):
    with TemporaryDirectory(dir=after.parent) as folder:
        tmp = Path(folder)
        old = unpack(before, tmp / 'old.sqlite')
        with closing(sqlite3.connect(old.as_uri() + '?immutable=1', uri=True)) as source:
            check_source(source)
            if checking:
                new = unpack(after, tmp / 'new.sqlite')
            else:
                new = after if after.suffix == '.sqlite' else tmp / 'new.sqlite'
                convert(source, new)
            with closing(sqlite3.connect(new.as_uri() + '?immutable=1', uri=True)) as dest:
                count = verify(source, dest)
        if not checking and after.suffix == '.zst':
            with new.open('rb') as stream:
                require(archive._compress(stream, after) == archive._decode(after), 'archive mismatch')
        return count


def inventory(folder, names):
    require(names and sorted(names) == archive.names(folder), f'save list mismatch: {folder}')
    files = [archive.existing(folder / story.slot(name).name) for name in sorted(names)]
    marker = folder / 'CURRENT'
    if archive.regular(marker):
        require(marker.read_text(encoding='utf-8').removesuffix('\n') in names, 'invalid CURRENT')
        files.append(marker)
    return {path.name: archive._stamp(path) for path in files}


def copy_checked(src, dst):
    digest = hashlib.sha256()
    with src.open('rb') as source, dst.open('xb') as output:
        dst.chmod(0o600)
        while chunk := source.read(archive.CHUNK):
            digest.update(chunk)
            output.write(chunk)
        output.flush()
        os.fsync(output.fileno())
    require(checksum(dst) == digest.digest(), f'copy mismatch: {src.name}')


def sync_dir(folder):
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(folder, names, stamps, before, after, backup):
    backup.mkdir(mode=0o700)  # Never reuse or overwrite an existing backup.
    for filename in stamps:
        copy_checked(before / filename, backup / filename)
    sync_dir(backup)
    sync_dir(backup.parent)
    require(inventory(folder, names) == stamps, 'source changed before publication')
    published = []
    try:
        for filename in stamps:
            if filename == 'CURRENT':
                continue
            (after / filename).replace(folder / filename)
            published.append(filename)
        sync_dir(folder)
    except BaseException:
        for filename in published:
            (before / filename).replace(folder / filename)
        sync_dir(folder)
        raise


def run(folder, names, *, apply=False, checking=False, backup=None):
    require((timeline.VERSION, timeline.DB_VERSION) == (14, 11), 'requires the v14/11 engine')
    require(not (apply and checking) and (apply or checking) == (backup is not None),
            'use --backup with --apply or --verify only')
    folder = folder.absolute()
    require(folder.is_dir(), 'missing save directory')
    if backup is not None:
        backup = backup.absolute()
        require(not backup.resolve().is_relative_to(folder.resolve()) and not backup.is_symlink(),
                'use a separate backup directory outside saves')
    with archive.locked(folder), TemporaryDirectory(dir=folder) as tmp, ExitStack() as locks:
        stamps = inventory(folder, names)
        before, after = Path(tmp) / 'original', Path(tmp) / 'staged'
        after.mkdir()
        if checking:
            before = backup
            require(inventory(backup, names).keys() == stamps.keys(), 'backup inventory mismatch')
        else:
            before.mkdir()
        for filename in stamps:
            path = folder / filename
            copy_checked(path, (after if checking else before) / filename)
            if apply and path.suffix == '.sqlite':
                # Reject WAL before opening read/write. Closing another fd for
                # this inode later would release SQLite's POSIX locks.
                check_header(before / filename)
                locks.enter_context(archive._exclusive(path))
        for filename in stamps:
            if filename == 'CURRENT':
                if checking:
                    require(checksum(before / filename) == checksum(after / filename), 'CURRENT changed')
                continue
            print(filename, end=': ', flush=True)
            count = process(before / filename, after / filename, checking)
            if apply:
                staged = after / filename
                staged.chmod(0o600)
                with staged.open('rb') as stream:
                    os.fsync(stream.fileno())
            print(f'v13/10 -> v14/11, {count} nodes checked')
        require(inventory(folder, names) == stamps, 'source changed during migration')
        if apply:
            publish(folder, names, stamps, before, after, backup)
            print(f'Published. Backup: {backup}')
        else:
            print('Verified against backup.' if checking else 'Dry run only. No saves replaced.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='create backup and replace all saves')
    mode.add_argument('--verify', action='store_true', help='compare migrated saves with pre-upgrade backup')
    parser.add_argument('--backup', type=Path, help='required for --apply (fresh) and --verify (existing)')
    parser.add_argument('--saves', type=Path, default=story.SLOTS)
    parser.add_argument('names', nargs='+', help='exact set of save names, without extensions')
    args = parser.parse_args()
    try:
        run(args.saves, args.names, apply=args.apply, checking=args.verify, backup=args.backup)
    except (ValueError, OSError, sqlite3.Error, zstd.ZstdError, KeyError, TypeError) as exc:
        parser.exit(1, f'migration failed: {exc}\n')
