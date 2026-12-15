"""Offline SQLite 11 -> 12 scope migration (snapshot schema 14 throughout).

Stop ALL clients, including external SQLite connections. From the repository root:
  PYTHONPATH=engine engine/.venv/bin/python -B tools/migrate_scopes.py --saves DIR NAME ...
Supply the complete inventory without suffixes. Default: private rehearsal only.
Use --apply --backup FRESH_DIR to publish, then --verify --backup SAME_DIR
before resuming play. Publication is atomic per file, not across slots. On an
interruption stay offline, preserve both sets, and recover the entire original
batch including CURRENT from the private backup with the old engine.
"""

import argparse
from compression import zstd
from contextlib import closing, ExitStack
from copy import deepcopy
import hashlib
from itertools import zip_longest
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import archive
import blocks
import cas
import local_files
import story
import timeline
from state import require


METADATA = ('branches', 'tags', 'active', 'save_identity', 'branch_revisions', 'turn_receipts', 'summaries')
SCHEMA = 'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name'


def check_source(db):
    objects = list(db.execute(SCHEMA))
    require(not any(name.lower().startswith('v8_') for _, name, _, _ in objects),
            'unsupported paired v8 save: independent scope history must not be discarded')
    require(db.execute('PRAGMA user_version').fetchone() == (11,), 'expected SQLite user_version=11')
    require({(kind, name) for kind, name, _, _ in objects if kind != 'index' and not name.startswith('sqlite_stat')}
            == {('table', name) for name in ('nodes', 'cas_objects', *METADATA)}, 'unsupported source schema')
    with closing(sqlite3.connect(':memory:')) as reference:
        timeline.schema(reference)
        for table in ('nodes', 'cas_objects', *METADATA):
            sql = f'PRAGMA table_xinfo({table})'
            require(list(db.execute(sql)) == list(reference.execute(sql)), f'unsupported table: {table}')
    require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
            and not db.execute('PRAGMA foreign_key_check').fetchone(), 'source integrity check failed')
    identity = db.execute('SELECT id FROM save_identity').fetchall()
    require(len(identity) == 1 and identity[0][0] and timeline.active(db), 'invalid identity or active branch')


def node_rows(db):
    # A replay traceback can keep an unfinished cursor alive past connection.close(),
    # preventing Windows from deleting the temporary database.
    return closing(db.execute(timeline._ROWS + 'ORDER BY n.id'))


def check_indexes(store, root, node):
    # Never silently discard an account found only in a damaged legacy index.
    require(not next(store.items(root, '@scope/'), None), f'node {node}: unexpected scopes in v14/11 save')
    order = dict(store.items(root, '@order/'))
    memories = dict(store.items(root, '@memory/'))
    for path, (seq, event) in store.items(root, 'events/'):
        key = path.removeprefix('events/')
        require(type(seq) is int and seq >= 0 and order.pop(f'@order/{seq:020}', None) == key,
                f'node {node}: invalid event order')
        for who in set(event['participants'] + event['witnesses']):
            require(memories.pop(f'@memory/{who}/{seq:020}', None) == key,
                    f'node {node}: invalid legacy memory index')
    require(not order and not memories, f'node {node}: orphan event or memory index')


def rebuild(source, path):
    from runtime import game

    store = cas.Store(source)
    with closing(sqlite3.connect(path)) as dest, dest, node_rows(source) as rows:
        source.backup(dest)
        dest.execute('BEGIN IMMEDIATE')
        last = previous = None
        for row, old in timeline._forward(source, rows):
            node, parent, step = row[:3]
            check_indexes(store, old[blocks.ROOT], node)
            if last != parent:
                previous = timeline.reader(dest, parent).hot
            # _forward mutates a single replay buffer. Do not give it (or our
            # delta base) to an upgrader that may edit its input in place.
            hot = game.upgrade(dest, deepcopy(old), deepcopy(previous))
            payload = timeline._frame(hot, step)
            if timeline.MARKER in timeline._decode(row):
                patch = timeline._changes(previous, hot)
                result = timeline._digest(hot)
                payload = {timeline.MARKER: timeline.DELTA, 'parent': parent, 'patch': patch,
                           'result': result, 'sha256': timeline._digest([parent, patch, result])}
            timeline._promote(dest, node, payload)
            last, previous = node, hot
        dest.execute('PRAGMA user_version=12')
    archive.existing(path)


def compare_table(left, right, table):
    sql = f'SELECT * FROM {table} ORDER BY 1'
    with closing(left.execute(sql)) as a, closing(right.execute(sql)) as b:
        require(all(x == y for x, y in zip_longest(a, b)), f'changed table: {table}')


def verify_records(node, store, root, view):
    from runtime import game

    # full() omits secondary indexes, simulation data and opaque records.
    # Compare the entire ordered maps, including JSON types and key order.
    require(view.get(game.MANIFEST) == game.FORMAT, f'node {node}: missing scopes')
    old = ((k, v) for k, v in store.items(root) if not k.startswith('@memory/'))
    new = ((k, v) for k, v in view.items('') if k != game.MANIFEST and not k.startswith('@scope/actors/'))
    for before, after in zip_longest(old, new):
        require(before and after and before[0] == after[0] and timeline._json(before[1]) == timeline._json(after[1]),
                f'node {node}: changed CAS record or legacy memory index remains')


def verify(source, dest):
    archive._check(dest)
    require(list(source.execute(SCHEMA)) == list(dest.execute(SCHEMA)), 'changed SQLite schema')
    for table in METADATA:
        compare_table(source, dest, table)
    # Include even unreachable objects. The old roots remain immutable, but
    # only the new roots (without @memory/) are referenced by the timeline.
    for digest, codec, data in source.execute('SELECT * FROM cas_objects'):
        require(dest.execute('SELECT codec,data FROM cas_objects WHERE digest=?', (digest,)).fetchone()
                == (codec, data), 'changed original cas_objects')
    store = cas.Store(source)
    count = 0
    with closing(sqlite3.connect(':memory:')) as summaries, node_rows(source) as src, node_rows(dest) as dst:
        summaries.execute('CREATE TABLE summaries (id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
        for (row, old), new in zip(timeline._forward(source, src), dst, strict=True):
            node = row[0]
            require(row[:3] == new[:3] and (timeline.MARKER in timeline._decode(row)) ==
                    (timeline.MARKER in timeline._decode(new)), f'node {node}: topology or keyframe changed')
            view = timeline.reader(dest, node)
            require(timeline._json(view.hot) == timeline._json({**old, blocks.ROOT: view.root}),
                    f'node {node}: hot frame changed')
            verify_records(node, store, old[blocks.ROOT], view)
            timeline.load(dest, node)
            timeline._summarize(summaries, node, old)
            require(timeline._json(timeline.summary(summaries, node)) == timeline._json(timeline.summary(dest, node)),
                    f'node {node}: invalid summary')
            summaries.execute('DELETE FROM summaries')
            count += 1
    require(count and count == dest.execute('SELECT count(*) FROM summaries').fetchone()[0], 'invalid summary count')
    return count


def readonly(path):
    return closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True))


def process(before, after, checking):
    with TemporaryDirectory(dir=after.parent) as folder:
        tmp = Path(folder)
        with readonly(unpack(before, tmp / 'old.sqlite')) as source:
            check_source(source)
            staged = after if not checking and after.suffix == '.sqlite' else tmp / 'staged.sqlite'
            rebuild(source, staged)
            new = unpack(after, tmp / 'new.sqlite') if checking else staged
            with readonly(new) as dest:
                count = verify(source, dest)
                if checking:
                    with readonly(staged) as expected:
                        compare_table(expected, dest, 'nodes')
                        compare_table(expected, dest, 'cas_objects')
        if not checking and after.suffix == '.zst':
            with staged.open('rb') as stream:
                require(archive._compress(stream, after) == archive._decode(after), 'archive mismatch')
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
    with local_files.directory(folder) as handle:
        local_files.sync_directory(handle)


def replace_slot(source, target):
    if os.name == 'nt' and target.suffix == '.sqlite':
        import win_files
        win_files.replace_reserved(source, target)
    else:
        source.replace(target)


def publish(folder, names, stamps, before, after, backup, changed):
    backup.mkdir(mode=0o700)
    saved = {}
    for filename in stamps:
        copy_checked(before / filename, backup / filename)
        saved[filename] = archive._stamp(backup / filename)
    sync_dir(backup)
    sync_dir(backup.parent)
    published = {}
    try:
        for filename, staged in changed.items():
            require(inventory(backup, names) == saved, 'backup changed before publication')
            require(archive._stamp(after / filename) == staged, 'staged file changed before publication')
            require(inventory(folder, names) == stamps | published, 'source changed before publication')
            target = folder / filename
            replace_slot(after / filename, target)
            current = archive._stamp(target)
            require(current[:4] == staged[:4], f'{filename}: concurrent replacement')
            published[filename] = current
        sync_dir(folder)
        require(inventory(backup, names) == saved, 'backup changed during publication')
        require(inventory(folder, names) == stamps | published, 'source changed during publication')
    except BaseException:
        for filename, stamp in reversed(published.items()):
            target = folder / filename
            logical = folder / filename.removesuffix('.zst')
            if archive.stored(logical) == target and archive._stamp(target) == stamp:
                replace_slot(before / filename, target)
        sync_dir(folder)
        raise


def batch(folder, names, transform, *, apply, checking, backup):
    require(not (apply and checking) and (apply or checking) == (backup is not None),
            'use --backup with --apply or --verify only')
    folder = folder.absolute()
    require(folder.is_dir() and not local_files.linked(folder.lstat()), 'expected a save directory')
    if backup is not None:
        backup = backup.absolute()
        require(not backup.resolve().is_relative_to(folder.resolve()) and not backup.is_symlink(),
                'use a separate backup directory outside saves')
    with archive.locked(folder), TemporaryDirectory(dir=folder if apply else None) as tmp, ExitStack() as locks:
        stamps = inventory(folder, names)
        before, after = Path(tmp) / 'original', Path(tmp) / 'staged'
        before.mkdir()
        after.mkdir()
        if checking:
            original = inventory(backup, names)
            require(original.keys() == stamps.keys(), 'backup inventory mismatch')
        for filename in stamps:
            path = folder / filename
            copy_checked(path, (after if checking else before) / filename)
            if checking:
                copy_checked(backup / filename, before / filename)
            if apply and path.suffix == '.sqlite':
                # No open/close of another fd for this inode after reservation:
                # on POSIX closing it would release the SQLite locks.
                check_header(before / filename)
                locks.enter_context(archive.reserve(path))
        changed = {}
        for filename in stamps:
            old, new = before / filename, after / filename
            if filename == 'CURRENT':
                if checking:
                    require(checksum(old) == checksum(new), 'CURRENT changed')
                continue
            print(filename, end=': ', flush=True)
            if transform(old, new, checking) and apply:
                new.chmod(0o600)
                local_files.sync_file(new)
                changed[filename] = archive._stamp(new)
        require(inventory(folder, names) == stamps, 'source changed during migration')
        if checking:
            require(inventory(backup, names) == original, 'backup changed during verification')
            print('Verified against backup.')
        elif changed:
            publish(folder, names, stamps, before, after, backup, changed)
            print(f'Published {len(changed)} saves. Backup: {backup}')
        else:
            print('Already up to date. No files replaced.' if apply else 'Dry run only. No saves replaced.')


def run(folder, names, *, apply=False, checking=False, backup=None):
    require((timeline.VERSION, timeline.DB_VERSION) == (14, 12), 'requires the v14/12 engine')

    def transform(old, new, checking):
        count = process(old, new, checking)
        print(f'v14/11 -> v14/12, {count} nodes checked')
        return True

    batch(folder, names, transform, apply=apply, checking=checking, backup=backup)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='rebuild and verify private copies only (default)')
    mode.add_argument('--apply', action='store_true', help='back up and replace all saves')
    mode.add_argument('--verify', action='store_true', help='compare with the pre-upgrade backup')
    parser.add_argument('--backup', type=Path, help='required for --apply (fresh) and --verify (existing)')
    parser.add_argument('--saves', type=Path, default=story.SLOTS, help='offline save directory (default: saves/)')
    parser.add_argument('names', nargs='+', help='exact set of save names, without extensions')
    args = parser.parse_args(argv)
    try:
        run(args.saves, args.names, apply=args.apply, checking=args.verify, backup=args.backup)
    except (ValueError, OSError, sqlite3.Error, zstd.ZstdError, KeyError, TypeError, ImportError) as exc:
        parser.exit(1, f'scope migration failed: {exc}\n')


if __name__ == '__main__':
    main()
