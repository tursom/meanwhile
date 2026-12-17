"""Measure v2 timeline pages in fresh Linux readers on the same restored history.

The API provides branch heads, not a node count or arbitrary ancestor lookup.
Count by scanning, check every parent separately and sample real page cursors.
"""
import argparse
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
from time import perf_counter_ns

if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)
from tools import store_workload as workload
from tools.bench_world_store import BACKENDS, sample


def fixture(path, count):
    with workload.opened(path.parent / 'builder', 'sqlite', create=True, nodes=[]) as db:
        for i in range(1, count):
            workload.check_commit(db.apply('bench', workload.request(i - 1, str(i))), i)
        db.manage('bench', dict(cmd='archive', archive_path=str(path)))


def build(path, backend, data):
    with workload.opened(path.parent / 'driver', 'sqlite', create=True, nodes=[]) as db:
        db.manage('bench', dict(cmd='restore', archive_path=str(data), target_uri=f'{backend}:{path}'))


def memory(field):
    return next(int(line.split()[1]) for line in Path('/proc/self/status').read_text().splitlines()
                if line.startswith(field + ':'))


def series(action, n, validate):
    times = []
    for _ in range(n):
        start = perf_counter_ns()
        value = action()
        times.append(perf_counter_ns() - start)
        validate(value)
    return sample(times)


def measure(path, backend, count):
    start = perf_counter_ns()
    with workload.opened(path, backend) as db:
        def head():
            return db.manage('bench', {'cmd': 'list_branches'})['branches']['main']

        def check_head(rev):
            if rev != count - 1:
                raise RuntimeError('unexpected head')

        def page(cursor=None, limit=128):
            return db.manage('bench', dict(cmd='timeline', branch='main', cursor=cursor, limit=limit))

        def check(result, rev, limit=128):
            rows = result['entries']
            if len(rows) != min(limit, rev + 1) or (result['next_cursor'] is None) != (rev < limit):
                raise RuntimeError('page size or cursor mismatch')
            for row in rows:
                if row != dict(revision=rev, parent_rev=rev - 1 if rev else None):
                    raise RuntimeError('page data mismatch')
                rev -= 1
            return rev

        check_head(head())
        reopen_ms = (perf_counter_ns() - start) / 1e6
        Path('/proc/self/clear_refs').write_text('5')
        baseline = memory('VmRSS')
        head_us = series(head, 101, check_head)
        first_us = series(page, 21, lambda result: check(result, count - 1))
        cursor, rev = None, count - 1

        def advance(result):
            nonlocal cursor, rev
            rev = check(result, rev)
            cursor = result['next_cursor']
            if cursor is None:
                rev = count - 1

        scroll_us = series(lambda: page(cursor), 101, advance)
        start = perf_counter_ns()
        anchors = []
        scanned, cursor = 0, None
        while True:
            anchors.append((cursor, count - 1 - scanned))
            result = page(cursor)
            scanned += len(result['entries'])
            cursor = result['next_cursor']
            if cursor is None:
                break
            if not result['entries'] or scanned >= count:
                raise RuntimeError('timeline cursor did not progress')
        scan_ms = (perf_counter_ns() - start) / 1e6
        if scanned != count:
            raise RuntimeError('timeline count mismatch')
        picks = random.Random(923).choices(anchors, k=101)
        queries, expected = iter(picks), iter(picks)
        anchor_us = series(lambda: page(next(queries)[0]), len(picks), lambda p: check(p, next(expected)[1]))
        # A different page width catches boundaries hidden by the first scan.
        start = perf_counter_ns()
        cursor, rev = None, count - 1
        while rev >= 0:
            result = page(cursor, 97)
            rev = check(result, rev, 97)
            cursor = result['next_cursor']
        verify_ms = (perf_counter_ns() - start) / 1e6
        return dict(backend=backend, nodes=scanned, reopen_ms=round(reopen_ms, 3), head_us=head_us,
                    first_us=first_us, scroll_us=scroll_us, anchor_us=anchor_us,
                    scan_ms=round(scan_ms, 3), verify_ms=round(verify_ms, 3),
                    baseline_kib=baseline, peak_growth_kib=memory('VmHWM') - baseline)


def main(*, sqlite_only=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/var/tmp'))
    parser.add_argument('--sizes', nargs='+', type=int, default=[1000, 10000, 100000] if sqlite_only else [10000, 100000])
    backends = ('sqlite',) if sqlite_only else BACKENDS
    parser.add_argument('--backends', nargs='+', choices=backends, default=backends)
    parser.add_argument('--opens', type=int, default=1, help='reader processes per restored database')
    parser.add_argument('--worker', choices=('build', 'measure'), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(*args.sizes, args.opens) < 1:
        parser.error('sizes and opens must be positive')
    if args.worker:
        path, backend = args.root / 'slot', args.backends[0]
        if args.worker == 'build':
            build(path, backend, args.root.parent / 'fixture.zst')
        else:
            print(json.dumps(measure(path, backend, args.sizes[0])))
        return
    args.root.mkdir(parents=True, exist_ok=True)
    for count in args.sizes:
        with tempfile.TemporaryDirectory(dir=args.root) as parent:
            fixture(Path(parent) / 'fixture.zst', count)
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
