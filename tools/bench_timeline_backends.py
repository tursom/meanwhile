"""Compare WorldStore timeline reads on equivalent, separately imported stores.

Use a Linux disk-backed --root. Run with the release python,lsm extension and
engine/ on PYTHONPATH. Import is fixture setup and is excluded from the timings.
"""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
from time import perf_counter_ns

from bench_world_store import BACKENDS, sample


def fixture(path, count):
    digest = hashlib.sha256()
    with path.open('xb') as out:
        def put(data):
            digest.update(data)
            out.write(data)

        header = dict(format='meanwhile.transfer/1', save_id='timeline-bench', active='main',
                      active_revision=count - 1, branches={'main': dict(head=count - 1, revision=count - 1)},
                      tags={}, preferences={})
        put(json.dumps(header).encode() + b'\n')
        for i in range(count):
            put(b'{"node":%d,"parent":%s,"step":%d,"state":{"step":%d},"private":{},'
                b'"summary":{"step":%d,"timeline":{"step":%d}}}\n' %
                (i, str(i - 1).encode() if i else b'null', i, i, i, i))
        out.write(json.dumps(dict(sha256=digest.hexdigest(), nodes=count, receipts=0)).encode() + b'\n')


def build(path, backend, data):
    from native_story import Story
    with closing(Story(path, backend=backend, create=True)) as db:
        db._world.import_file(data)
        if backend != 'sqlite':
            db._world.flush_lsm()


def memory(field):
    return next(int(line.split()[1]) for line in Path('/proc/self/status').read_text().splitlines()
                if line.startswith(field + ':'))


def measure(path, backend, count):
    from native_story import Story
    import timeline

    def series(action, n, validate):
        times = []
        for _ in range(n):
            start = perf_counter_ns()
            value = action()
            times.append(perf_counter_ns() - start)
            validate(value)
        return sample(times)

    rng = random.Random(923)
    start = perf_counter_ns()
    with closing(Story(path, backend=backend)) as db:
        info = db.info()
        reopen_ms = (perf_counter_ns() - start) / 1e6
        if info['branches']['main']['head'] != count - 1:
            raise RuntimeError('unexpected head')
        Path('/proc/self/clear_refs').write_text('5')
        baseline = memory('VmRSS')
        def check_count(n):
            if n != count:
                raise RuntimeError('wrong count')

        def check(rows, head):
            if len(rows) != min(128, head + 1):
                raise RuntimeError('page size mismatch')
            for offset, row in enumerate(rows):
                i = head - offset
                if row != (i, i - 1 if i else None, i, {'step': i}):
                    raise RuntimeError('page data mismatch')

        count_us = series(lambda: timeline.node_count(db), 101, check_count)
        first_us = series(lambda: timeline.node_page(db), 21, lambda page: check(page[0], count - 1))
        cursor = None
        head = count - 1

        def advance(page):
            nonlocal cursor, head
            rows, cursor = page
            check(rows, head)
            head -= len(rows)
            if (cursor is None) != (head < 0):
                raise RuntimeError('cursor mismatch')
            if cursor is None:
                head = count - 1
        scroll_us = series(lambda: timeline.node_page(db, cursor=cursor), 101, advance)
        anchors = [rng.randrange(127, count) for _ in range(101)]
        pick, expected = iter(anchors), iter(anchors)
        ancestor_us = series(lambda: timeline.node_page(db, ancestor=next(pick)), len(anchors),
                             lambda page: check(page[0], next(expected)))
        start = perf_counter_ns()
        scanned = sum(1 for _ in timeline.nodes(db))
        scan_ms = (perf_counter_ns() - start) / 1e6
        start = perf_counter_ns()
        verified = db._call('check_timeline')
        verify_ms = (perf_counter_ns() - start) / 1e6
        if scanned != count or verified != count:
            raise RuntimeError('timeline mismatch')
        return dict(backend=backend, nodes=count, reopen_ms=round(reopen_ms, 3), count_us=count_us,
                    first_us=first_us, scroll_us=scroll_us, ancestor_us=ancestor_us,
                    scan_ms=round(scan_ms, 3), verify_ms=round(verify_ms, 3),
                    baseline_kib=baseline, peak_growth_kib=memory('VmHWM') - baseline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('native/target'))
    parser.add_argument('--sizes', nargs='+', type=int, default=[10000, 100000])
    parser.add_argument('--backends', nargs='+', choices=BACKENDS, default=BACKENDS)
    parser.add_argument('--opens', type=int, default=1, help='reader processes per imported database')
    parser.add_argument('--worker', choices=('build', 'measure'), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(args.sizes) < 128:
        parser.error('at least 128 nodes required')
    if args.opens < 1:
        parser.error('at least one reader required')
    if args.worker:
        path, backend = args.root / 'slot', args.backends[0]
        if args.worker == 'build':
            build(path, backend, args.root.parent / 'fixture.jsonl')
        else:
            print(json.dumps(measure(path, backend, args.sizes[0])))
        return
    args.root.mkdir(parents=True, exist_ok=True)
    for count in args.sizes:
        with tempfile.TemporaryDirectory(dir=args.root) as parent:
            fixture(Path(parent) / 'fixture.jsonl', count)
            for backend in args.backends:
                with tempfile.TemporaryDirectory(dir=parent) as root:
                    command = [sys.executable, '-B', __file__, '--root', root, '--sizes', str(count),
                               '--backends', backend, '--worker']
                    subprocess.run([*command, 'build'], check=True)
                    for number in range(1, args.opens + 1):
                        row = json.loads(subprocess.check_output([*command, 'measure']))
                        if args.opens > 1:
                            row['open_number'] = number
                        print(json.dumps(row), flush=True)


if __name__ == '__main__':
    main()
