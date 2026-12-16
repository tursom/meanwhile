"""Offline storage differential test. Synthetic data only; run from the repo root."""
import argparse
from contextlib import closing
from functools import partial
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import random
import sqlite3
import tempfile

import export_native as transfer
import story
from test_blocks import large_world, turn, tree


def extension(path):
    spec = importlib.util.spec_from_file_location('meanwhile_native', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def populate(path, count, diverse):
    rng = random.Random(832)
    with closing(sqlite3.connect(path)) as db, db:
        tree.schema(db)
        tree.start(db, large_world(1000))
        for i in range(count):
            prefix = f'第{i:03}次。'
            body = (''.join(chr(rng.randrange(0x4e00, 0x5600)) for _ in range(594)) if diverse
                    else '她望着下雪的街道。' * 66)
            draft = turn(input=f'观察{i}', narration=prefix+body,
                         changes={'characters': {'anna': {'pose': f'坐在第{i}号椅子上'}}})
            version = story.version(path, db, i, tree.window(db, i), branch='main')
            args = argparse.Namespace(command='commit', version=version, turn=draft, regenerate=False)
            out = io.StringIO()
            result = story.execute(db, path, args, branch='main', emit=partial(print, file=out))
            result['text'] = out.getvalue()
            digest = hashlib.sha256(json.dumps([path.stem, 'main', version, draft, False], sort_keys=True).encode()).hexdigest()
            db.execute('INSERT INTO turn_receipts VALUES (?,?,?)',
                       (f'req-{i}', digest, json.dumps(result, ensure_ascii=False)))


def equal(actual, expected, label):
    # Plain Python equality conflates true, 1 and 1.0, and both signs of zero.
    if json.dumps(actual, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False):
        raise ValueError(f'native transfer mismatch: {label}')


def check(lib, directory, count, diverse):
    old, stream, new = [directory / name for name in ('sample.sqlite', 'export.jsonl', 'new.db')]
    populate(old, count, diverse)
    transfer.export(old, stream)
    with closing(lib.World(new, create=True)) as db:
        info = json.loads(db.import_file(stream))
    with closing(lib.World(new)) as db, stream.open('rb') as f:
        def request(**cmd):
            return json.loads(db.execute(json.dumps(cmd)))
        header = json.loads(next(f))
        header.pop('format')
        equal(info, dict(header, next=count+1), 'header')
        equal(info, request(op='info'), 'reopen')
        for i in range(count+1):
            row = json.loads(next(f))
            for part in ('state', 'private', 'summary'):
                equal(request(op='read', node=i, section=part), row.pop(part), (i, part))
            record = request(op='read', node=i, section='record')
            root = record.pop('root')
            if len(root) != 64 or bytes.fromhex(root).hex() != root:
                raise ValueError(f'invalid native root: {i}')
            equal(record, row, i)
        for _ in range(count):
            row = json.loads(next(f))
            equal(request(op='receipt', request_id=row['request_id']), row['result'], row['request_id'])
        equal(json.loads(next(f))['nodes'], count+1, 'footer')
    return {'old_bytes': old.stat().st_size, 'native_bytes': new.stat().st_size,
            'verified_nodes': count+1, 'verified_receipts': count}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lib', type=Path, default=Path('native/target/release/libmeanwhile_native.so'))
    parser.add_argument('--turns', type=int, default=100)
    parser.add_argument('--diverse', action='store_true')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(check(extension(args.lib.resolve()), Path(folder), args.turns, args.diverse)))
