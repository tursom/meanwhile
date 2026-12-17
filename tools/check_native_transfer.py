"""Differential v2 check using only synthetic SQLite, native archive and BlobDB stores."""
import argparse
import hashlib
import json
from pathlib import Path
import random
import sys
import tempfile

if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)
from tools import export_native, store_workload as workload
from tools.convert_world_store import convert


def equal(actual, expected, label):
    if json.dumps(actual, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False):
        raise ValueError(f'native transfer mismatch: {label}')


def turns(count, diverse):
    rng = random.Random(832)
    for i in range(1, count + 1):
        body = (''.join(chr(rng.randrange(0x4e00, 0x5600)) for _ in range(594)) if diverse
                else '她望着下雪的街道。' * 66)
        yield i, f'第{i:03}次。{body}', f'坐在第{i}号椅子上'


def history(db):
    cursor = None
    rows = []
    while True:
        page = db.manage('bench', dict(cmd='timeline', branch='main', cursor=cursor, limit=64))
        rows.extend(page['entries'])
        cursor = page['next_cursor']
        if cursor is None:
            return rows


def check(directory, count, diverse):
    source, archive, target = [directory / name for name in ('sample.sqlite', 'export.sqlite.zst', 'new.blobdb')]
    receipts, views = [], []
    with workload.opened(source, 'sqlite', create=True) as db:
        for i, body, pose in turns(count, diverse):
            result = db.apply('bench', workload.request(i, str(i), body, pose))
            workload.check_commit(result, i + 1)
            delivery, = result['deliveries']
            equal(workload.unpack_value(delivery['payload']), {'text': body}, ('delivery', i))
            receipts.append(result)
            view = db.query('bench', workload.query(i + 1))
            workload.check_page(view, i + 1, body, pose)
            views.append(view)
        db.manage('bench', dict(cmd='tag', name='bootstrap', branch='main', at=1))
        catalog = db.manage('bench', {'cmd': 'list_branches'})
        expected = [dict(revision=r, parent_rev=r - 1 if r else None) for r in range(count + 1, -1, -1)]
        equal(history(db), expected, 'source lineage')
    before = hashlib.sha256(source.read_bytes()).digest()
    digest = export_native.export(source, archive, options=workload.OPTIONS)['sha256']
    convert(archive, target, options=workload.OPTIONS, expect_digest=digest)
    if hashlib.sha256(source.read_bytes()).digest() != before:
        raise ValueError('source changed')
    with workload.opened(target, 'blobdb') as db:
        equal(db.manage('bench', {'cmd': 'list_branches'}), catalog, 'reopen')
        equal(history(db), expected, 'restored lineage')
        for i, body, pose in turns(count, diverse):
            equal(db.query('bench', workload.query(i + 1)), views[i - 1], ('query', i))
            replay = db.apply('bench', workload.request(i, str(i), body, pose))
            equal(replay, {**receipts[i - 1], 'replayed': True}, ('receipt', i))
        equal(history(db), expected, 'replay advanced head')
    return dict(source_bytes=source.stat().st_size, archive_bytes=archive.stat().st_size,
                native_bytes=sum(p.stat().st_size for p in target.rglob('*') if p.is_file()),
                verified_nodes=len(expected), verified_receipts=count, sha256=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--turns', type=int, default=100)
    parser.add_argument('--diverse', action='store_true')
    args = parser.parse_args()
    if args.turns < 0:
        parser.error('turns must be nonnegative')
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(check(Path(folder), args.turns, args.diverse)))


if __name__ == '__main__':
    main()
