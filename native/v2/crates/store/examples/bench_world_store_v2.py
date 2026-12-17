"""Run the release example once per private, disk-backed v2 store on Linux."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import runpy
import tempfile

HERE = Path(__file__).resolve().parent
legacy = runpy.run_path(str(HERE.parents[4] / 'tools' / 'bench_world_store.py'))


def fixture(stream, case, count, reads):
    # Little-endian u32 counts, then one digest and three length-prefixed UTF-8
    # strings per commit. Each read carries its revision and expected page hash.
    stream.write(struct.pack('<II', count, reads))
    logical = 0
    pages = []
    for i in range(1, count + 1):
        raw = legacy['command'](case, i).encode()
        logical += len(raw)
        turn = json.loads(raw)['turn']
        page, pose, last = turn['edits']
        if (turn['branch'] != 'main' or turn['request_id'] != str(i)
                or turn['expected'] != dict(head=i - 1, revision=i - 1)
                or page['path'] != ['page'] or page['op'] != 'set'
                or pose != dict(op='set', path=['pose'], value=i)
                or last != dict(op='set_private', path=['last'], value=i)):
            raise ValueError(f'legacy command changed at {case} {i}')
        stream.write(hashlib.sha256(raw).digest())
        for value in (page['value'], turn['result']['rendered'], turn['result']['text']):
            data = value.encode()
            stream.write(struct.pack('<I', len(data)))
            stream.write(data)
        pages.append(hashlib.sha256(page['value'].encode()).digest())

    rng = random.Random(923)
    for _ in range(reads):
        i = rng.randint(1, count)
        stream.write(struct.pack('<I', i))
        stream.write(pages[i - 1])
    return logical


def run(binary, root, backend, stream, count, reads):
    stream.seek(0)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        output = subprocess.check_output([binary, backend, temp], stdin=stream)
    row = json.loads(output)
    writes, timings = row.pop('writes_ns'), row.pop('reads_ns')
    if len(writes) != count or len(timings) != reads:
        raise ValueError('incomplete timing samples')
    return dict(backend=backend, commits=count, reads=reads,
                write_us=legacy['sample'](writes), read_us=legacy['sample'](timings),
                commits_per_s=round(count * 1e9 / sum(writes), 2), **row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bin', type=Path, default=HERE.parents[2] / 'target/release/examples/bench_world_store')
    parser.add_argument('--root', type=Path, default=HERE)
    parser.add_argument('--backends', nargs='+', choices=['sqlite', 'blobdb'], default=['sqlite', 'blobdb'])
    parser.add_argument('--cases', nargs='+', choices=['turn', 'large'], default=['turn'])
    parser.add_argument('--count', type=int)
    parser.add_argument('--reads', type=int, default=1000)
    parser.add_argument('--repeat', type=int, default=1)
    args = parser.parse_args()
    if min(args.repeat, args.reads, args.count if args.count is not None else 1) <= 0:
        parser.error('counts must be positive')
    if not args.bin.is_file():
        parser.error(f'build the release example first or supply --bin (missing {args.bin})')
    root = args.root.resolve()
    root.mkdir(exist_ok=True, parents=True)
    for number in range(1, args.repeat + 1):
        for case in args.cases:
            count = args.count or legacy['CASES'][case]
            # Only the replay input is in memory. Both backends use the same bytes.
            with os.fdopen(os.memfd_create('wp09'), 'w+b') as stream:
                logical = fixture(stream, case, count, args.reads)
                for backend in args.backends if number % 2 else reversed(args.backends):
                    row = run(args.bin.resolve(), root, backend, stream, count, args.reads)
                    print(json.dumps(dict(run=number, case=case, request_bytes=logical, **row)), flush=True)


if __name__ == '__main__':
    main()
