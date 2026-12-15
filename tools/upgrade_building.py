"""Offline building/1 backfill for v14/11 saves. Stop all clients until verified.

From repository root, with the complete set of slot names (without suffixes):
  PYTHONPATH=engine engine/.venv/bin/python -B tools/upgrade_building.py --dry-run 甲 乙
  PYTHONPATH=engine engine/.venv/bin/python -B tools/upgrade_building.py --apply --backup ../before-building 甲 乙
  PYTHONPATH=engine engine/.venv/bin/python -B tools/upgrade_building.py --verify --backup ../before-building 甲 乙

Use a fresh private backup outside saves. Publication is atomic per slot, not per
batch. On interruption stay offline and check the entire batch against the backup.
"""

import argparse
from compression import zstd
from contextlib import closing, ExitStack
from itertools import zip_longest
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import archive
import blocks
import evolution
import local_files
import story
import timeline
from state import require

if __package__:
    from . import migrate_v14 as offline
else:
    import migrate_v14 as offline


def building(state):
    rt = state['evolution']
    native = not rt or evolution.layer(rt)['space'] == 'native'
    enabled = native and any('inventory.Carrier' in person['capabilities'] and 'inventory' in person
                             for person in state['characters'].values())
    return {
        'version': 1, 'enabled': enabled,
        'policies': dict.fromkeys(state['scenes'], 'commonsense') if enabled else {},
        'catalog': {},
        'templates': {'ordinary': {'kind': 'ordinary', 'name': '普通物品'}} if enabled else {},
        'sources': {}, 'recipes': {}, 'used': [], 'groups': {},
        'guidance': '实际操作先查已有实体和背景；取放、消耗、晋升按动作预演。' if enabled else '',
    }


def missing(frame):
    return 'resources' in frame and 'building' not in frame['resources']


def upgraded(frame, config):
    return {**frame, 'resources': {**frame['resources'], 'building': config}}


def rebuild(source, path):
    # timeline.rebuild repacks full() and loses simulation-only records, serials
    # and unreferenced CAS objects. Clone everything, then replace only envelopes
    # via timeline's frame writer. Never replay a turn or recompile the catalog.
    with closing(sqlite3.connect(path)) as dest, dest:
        source.backup(dest)
        dest.execute('BEGIN IMMEDIATE')
        changed = set()
        for node, parent, step, _ in timeline.summaries(source):
            chain = timeline._chain(source, node)
            hot = timeline._materialize(chain)
            if missing(hot):
                config = building(blocks.View(source, hot).full())
                hot = upgraded(hot, config)
                changed.add(node)
            elif len(chain) == 1 or parent not in changed:
                continue
            # Even a preconfigured child may inherit a newly added parent field.
            # Diff against its actual rebuilt parent, never the preceding row.
            payload = timeline._frame(hot, step)
            if len(chain) > 1:
                patch = timeline._changes(timeline.reader(dest, parent).hot, hot)
                result = timeline._digest(hot)
                payload = {timeline.MARKER: timeline.DELTA, 'parent': parent, 'patch': patch,
                           'result': result, 'sha256': timeline._digest([parent, patch, result])}
            timeline._promote(dest, node, payload)
    archive.existing(path)


def verify(source, dest):
    archive._check(dest)
    schema = 'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name'
    require(list(source.execute(schema)) == list(dest.execute(schema)), 'SQLite schema changed')
    for table in offline.UNCHANGED:
        sql = f'SELECT * FROM {table} ORDER BY 1'
        with closing(source.execute(sql)) as old, closing(dest.execute(sql)) as new:
            require(all(a == b for a, b in zip_longest(old, new)), f'changed table: {table}')

    total = added = enabled = 0
    with closing(sqlite3.connect(':memory:')) as summaries:
        timeline.schema(summaries)
        for old, new in zip(timeline.summaries(source), timeline.summaries(dest), strict=True):
            node, _, _, summary = old
            require(old == new, f'node {node}: topology or summary changed')
            before, after = timeline.reader(source, node), timeline.reader(dest, node)
            expected, facts = before.hot, before.full()
            if missing(expected):
                config = building(facts)
                expected, facts = upgraded(expected, config), upgraded(facts, config)
                added += 1
                enabled += int(config['enabled'])
            require(timeline._json(expected) == timeline._json(after.hot), f'node {node}: hot frame mismatch')
            require(timeline._json(facts) == timeline._json(after.full()), f'node {node}: snapshot mismatch')
            # full() does not visit every secondary index or simulation record.
            for _ in after.items(''):
                pass
            timeline._summarize(summaries, node, after.hot)
            require(timeline._json(timeline.summary(summaries, node)) == timeline._json(summary),
                    f'node {node}: invalid summary')
            total += 1
    require(total == dest.execute('SELECT count(*) FROM summaries').fetchone()[0], 'extra summaries')
    return total, added, enabled


def process(before, after, checking):
    with TemporaryDirectory(dir=after.parent) as folder:
        tmp = Path(folder)
        old = offline.unpack(before, tmp / 'old.sqlite')
        with closing(sqlite3.connect(old.as_uri() + '?mode=ro&immutable=1', uri=True)) as source:
            archive._check(source)
            objects = source.execute("SELECT type,name FROM sqlite_master WHERE type != 'index' AND name NOT GLOB 'sqlite_stat[1-4]'")
            require(set(objects) == {('table', name) for name in ('nodes', *offline.UNCHANGED)},
                    'unexpected source schema')
            identity = source.execute('SELECT id FROM save_identity').fetchall()
            require(len(identity) == 1 and identity[0][0], 'invalid save identity')
            if checking:
                new = offline.unpack(after, tmp / 'new.sqlite')
            else:
                new = after if after.suffix == '.sqlite' else tmp / 'new.sqlite'
                rebuild(source, new)
            with closing(sqlite3.connect(new.as_uri() + '?mode=ro&immutable=1', uri=True)) as dest:
                total, added, enabled = verify(source, dest)
        if added and not checking and after.suffix == '.zst':
            with new.open('rb') as stream:
                require(archive._compress(stream, after) == archive._decode(after), 'archive mismatch')
        return total, added, enabled


def publish(folder, names, stamps, before, after, backup, changed):
    backup.mkdir(mode=0o700)
    for filename in stamps:
        offline.copy_checked(before / filename, backup / filename)
    offline.sync_dir(backup)
    offline.sync_dir(backup.parent)
    published = {}
    try:
        for filename in changed:
            require(offline.inventory(folder, names) == stamps | published, 'source changed before publication')
            target = folder / filename
            staged = archive._stamp(after / filename)
            offline.replace_slot(after / filename, target)
            current = archive._stamp(target)
            require(current[:4] == staged[:4], f'{filename}: concurrent replacement')
            published[filename] = current
        offline.sync_dir(folder)
        require(offline.inventory(folder, names) == stamps | published, 'source changed during publication')
    except BaseException:
        for filename, stamp in published.items():
            target = folder / filename
            logical = folder / filename.removesuffix('.zst')
            if archive.stored(logical) == target and archive._stamp(target) == stamp:
                offline.replace_slot(before / filename, target)
        offline.sync_dir(folder)
        raise


def run(folder, names, *, apply=False, checking=False, backup=None):
    require((timeline.VERSION, timeline.DB_VERSION) == (14, 11), 'requires the v14/11 engine')
    require(not (apply and checking) and (apply or checking) == (backup is not None),
            'use --backup with --apply or --verify only')
    folder = folder.absolute()
    require(folder.is_dir() and not folder.is_symlink(), 'expected a save directory')
    if backup is not None:
        backup = backup.absolute()
        require(not backup.resolve().is_relative_to(folder.resolve()) and not backup.is_symlink(),
                'use a separate backup directory outside saves')
    with archive.locked(folder), TemporaryDirectory(dir=folder if apply else None) as tmp, ExitStack() as locks:
        stamps = offline.inventory(folder, names)
        before, after = Path(tmp) / 'original', Path(tmp) / 'staged'
        after.mkdir()
        if checking:
            before = backup
            original = offline.inventory(backup, names)
            require(original.keys() == stamps.keys(), 'backup inventory mismatch')
        else:
            before.mkdir()
        for filename in stamps:
            path = folder / filename
            offline.copy_checked(path, (after if checking else before) / filename)
            if apply and path.suffix == '.sqlite':
                # Do not open/close another fd for a reserved inode: on POSIX
                # that would release the SQLite lock before publication.
                offline.check_header(before / filename)
                locks.enter_context(archive.reserve(path))
        changed = []
        for filename in stamps:
            old, new = before / filename, after / filename
            if filename == 'CURRENT':
                if checking:
                    require(offline.checksum(old) == offline.checksum(new), 'CURRENT changed')
                continue
            print(filename, end=': ', flush=True)
            total, added, enabled = process(old, new, checking)
            print(f'{total} nodes checked, {added} additions ({enabled} enabled, {added - enabled} disabled)')
            if apply and added:
                new.chmod(0o600)
                local_files.sync_file(new)
                changed.append(filename)
        require(offline.inventory(folder, names) == stamps, 'source changed during migration')
        if checking:
            require(offline.inventory(backup, names) == original, 'backup changed during verification')
            print('Verified against backup.')
        elif changed:
            publish(folder, names, stamps, before, after, backup, changed)
            print(f'Published {len(changed)} saves. Backup: {backup}')
        else:
            print('Already up to date. No files replaced.' if apply else 'Dry run only. No saves replaced.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='rebuild and verify private copies only (default)')
    mode.add_argument('--apply', action='store_true', help='back up all saves and replace changed slots')
    mode.add_argument('--verify', action='store_true', help='compare with the pre-upgrade backup')
    parser.add_argument('--backup', type=Path, help='required for --apply (fresh) and --verify (existing)')
    parser.add_argument('--saves', type=Path, default=story.SLOTS)
    parser.add_argument('names', nargs='+', help='exact set of save names, without extensions')
    args = parser.parse_args(argv)
    try:
        run(args.saves, args.names, apply=args.apply, checking=args.verify, backup=args.backup)
    except (ValueError, OSError, sqlite3.Error, zstd.ZstdError, KeyError, TypeError) as exc:
        parser.exit(1, f'building upgrade failed: {exc}\n')


if __name__ == '__main__':
    main()
