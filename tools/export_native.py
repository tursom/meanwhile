"""One-shot logical export with the frozen Python v14/12 release (Python 3.14).

  engine/.venv/bin/python -B tools/export_native.py COPY.sqlite NEW.jsonl

Use trusted, isolated directories outside saves/. Stop all writers before
making the standalone rollback-journal copy. No WAL, sidecars, cold archives
or live connections: immutable SQLite reads do not take locks. The output is
plaintext, includes private history and repeats a full world per node. The
destination filesystem must support exclusive publication (hard links on
POSIX). This does not migrate host configuration, authority or caches.
"""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'engine'))

import archive
import blocks
import local_files
from runtime import store
from state import require
import timeline


FORMAT = 'meanwhile.transfer/1'
SIDECARS = ('-journal', '-wal', '-shm')


def _frozen(path):
    require(archive.regular(path), 'expected a standalone SQLite file')
    for suffix in SIDECARS:
        require(not archive.regular(path.with_name(path.name + suffix)), 'SQLite sidecar present')
    return archive._stamp(path)


def _schema(db):
    require((getattr(timeline, 'VERSION', None), timeline.DB_VERSION) == (14, 12), 'requires frozen v14/12 engine')
    # Reject extra tables/columns rather than silently lose independent history.
    sql = "SELECT type,name FROM sqlite_schema WHERE type!='index' AND name NOT GLOB 'sqlite_stat[1-4]'"
    objects = set(db.execute(sql))
    preferences = ('table', 'save_preferences') in objects
    with closing(sqlite3.connect(':memory:')) as reference:
        timeline.schema(reference)
        if preferences:
            timeline.init_narration_length(reference, 'medium')
        require(objects == set(reference.execute(sql)), 'unsupported SQLite schema')
        for _, table in objects:
            for pragma in ('table_xinfo', 'foreign_key_list'):
                query = f'PRAGMA {pragma}({table})'
                require(list(db.execute(query)) == list(reference.execute(query)), f'unsupported table: {table}')
    archive._check(db)
    require(not db.execute('SELECT 1 FROM branch_revisions WHERE branch IS NULL').fetchone(), 'orphan revision')
    require(not db.execute('SELECT 1 FROM summaries s LEFT JOIN nodes n ON s.id=n.id WHERE n.id IS NULL').fetchone(),
            'orphan summary')
    return preferences


def _name(value):
    require(isinstance(value, str) and value, 'invalid identifier')
    return value


def _number(value):
    require(type(value) is int and value >= 0, 'expected a nonnegative integer')
    return value


def _header(db):
    has_preferences = _schema(db)
    (identity,), = db.execute('SELECT id FROM save_identity')
    (active, revision), = db.execute('SELECT branch, revision FROM active')
    branches = {}
    for name, head, stamp in db.execute('''SELECT name,head,coalesce(revision,0) FROM branches
            LEFT JOIN branch_revisions ON branch=name ORDER BY name'''):
        branches[_name(name)] = dict(head=_number(head), revision=_number(stamp))
    tags = {_name(key): _number(value) for key, value in db.execute('SELECT name,node FROM tags ORDER BY name')}
    preferences = {}
    if has_preferences:
        for key, value in db.execute('SELECT name,value FROM save_preferences ORDER BY name'):
            require(isinstance(value, str), 'invalid preference')
            preferences[_name(key)] = value
    return dict(format=FORMAT, save_id=_name(identity), active=_name(active), active_revision=_number(revision),
                branches=branches, tags=tags, preferences=preferences)


def _object(raw):
    require(isinstance(raw, str), 'expected JSON text')
    value = json.loads(raw, object_pairs_hook=timeline._object, parse_constant=timeline._finite,
                       parse_float=timeline._finite)
    require(isinstance(value, dict), 'expected JSON object')
    return value


def _private(view, state):
    # Drop only records exactly reproducible from the logical world. In
    # particular, keep event/queue sequence numbers, all generations of actor
    # records, program KV, simulation overlays and unknown keys verbatim.
    derived = blocks._records(state)
    private = {key: view.hot[key] for key in ('$serial', '$simulation') if key in view.hot}
    previous = None
    for key, value in view.items(''):
        require(previous is None or previous < key, 'invalid CAS key order')
        previous = key
        if key in derived and timeline._json(derived[key]) == timeline._json(value):
            continue
        require(key not in private, 'private key collides with hot metadata')
        private[key] = value
    if any(key.startswith(store.PREFIX) for key in private):
        # Validate the program and generation pairs, but export the original
        # keys, not computed roots, a branch head or a delivery token.
        store._read(view.store, view.root)
    # Deletions leave gaps. Never renumber events or pending tasks; actor
    # accounts can still refer to sequence numbers no longer in the world.
    serial = private['$serial']
    for key, record in private.items():
        if key.startswith('events/'):
            seq, _ = record
            require(_number(seq) < serial and private.get(f'@order/{seq:020}') == key.removeprefix('events/'),
                    'invalid event sequence')
        elif key.startswith('@order/'):
            require(key == f"@order/{private['events/' + record][0]:020}", 'invalid event order')
        elif key.startswith('@due/'):
            seq = int(key.rsplit('/', 1)[1])
            require(0 <= seq < serial and key == blocks._queue_key(record['due'], seq), 'invalid task sequence')
    return private


def _line(record):
    return (timeline._json(record) + '\n').encode('utf-8')


def _write(db, stream):
    digest = hashlib.sha256()

    def emit(record):
        raw = _line(record)
        stream.write(raw)
        digest.update(raw)

    emit(_header(db))
    nodes = receipts = 0
    sql = '''SELECT n.id,n.parent_id,n.step,s.data FROM nodes n
             LEFT JOIN summaries s ON s.id=n.id ORDER BY n.id'''
    with closing(db.execute(sql)) as rows:
        for node, parent, step, raw in rows:
            try:
                view = timeline.reader(db, node)
                state = view.full()
                summary = _object(raw)
                require(_number(summary.get('step')) == step, 'summary step mismatch')
                emit(dict(node=node, parent=parent, step=step, state=state,
                          private=_private(view, state), summary=summary))
            except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError) as exc:
                raise ValueError(f'invalid node {node} ({type(exc).__name__})') from exc
            nodes += 1
    sql = 'SELECT request_id,digest,result FROM turn_receipts ORDER BY request_id'
    with closing(db.execute(sql)) as rows:
        for request_id, request_digest, raw in rows:
            result = _object(raw)
            if 'node' in result:
                row = db.execute('SELECT step FROM nodes WHERE id=?', (_number(result['node']),)).fetchone()
                require(row and _number(result.get('step', row[0])) == row[0], 'invalid receipt node')
            emit(dict(request_id=_name(request_id), digest=_name(request_digest), result=result))
            receipts += 1

    footer = dict(nodes=nodes, receipts=receipts, sha256=digest.hexdigest())
    last = _line(footer)
    stream.write(last)
    stream.flush()
    os.fsync(stream.fileno())
    # Check the complete staged file, including the separately framed footer.
    digest.update(last)
    stream.seek(0)
    require(hashlib.file_digest(stream, 'sha256').digest() == digest.digest(), 'export readback mismatch')
    return footer


def export(source, target):
    source, target = Path(source).absolute(), Path(target).absolute()
    src_dir, dst_dir = source.parent.resolve(), target.parent.resolve()
    for folder in (src_dir, dst_dir):
        require(not folder.is_relative_to(ROOT / 'saves'), 'use isolated copies outside saves/')
    require(target.name and target.name != '..', 'invalid destination')
    require(all(dst_dir / target.name != src_dir / (source.name + suffix) for suffix in SIDECARS),
            'destination is a SQLite sidecar')
    if os.path.lexists(target):
        raise FileExistsError(target)
    stamp = _frozen(source)
    with source.open('rb') as src:
        header = src.read(20)
    require(header.startswith(b'SQLite format 3\0') and header[18:] == b'\x01\x01',
            'expected standalone rollback-journal SQLite')

    with local_files.directory(target.parent) as folder:
        tmp = f'.transfer-{secrets.token_hex(16)}.tmp'
        fd = local_files.open_file(folder, tmp, os.O_CREAT | os.O_EXCL | os.O_RDWR)
        try:
            uri = source.as_uri() + '?mode=ro&immutable=1'
            with os.fdopen(fd, 'w+b') as stream, closing(sqlite3.connect(uri, uri=True)) as db:
                db.execute('PRAGMA query_only=ON')
                db.execute('PRAGMA trusted_schema=OFF')
                db.execute('BEGIN')
                footer = _write(db, stream)
            require(_frozen(source) == stamp, 'source changed during export')
            local_files.publish_new(folder, tmp, target.name)
        except BaseException:
            local_files.unlink(folder, tmp)
            raise
        local_files.sync_directory(folder)
    return footer


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('source', type=Path, help='frozen standalone SQLite copy')
    parser.add_argument('target', type=Path, help='new, private JSONL path')
    args = parser.parse_args(argv)
    try:
        footer = export(args.source, args.target)
    except (OSError, ValueError, sqlite3.Error, RecursionError, OverflowError) as exc:
        parser.exit(1, f'export failed: {exc}\n')
    print(timeline._json(footer))


if __name__ == '__main__':
    main()
