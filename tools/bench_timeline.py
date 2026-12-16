"""SQLite timeline size sweep. Each measurement runs in a fresh reader process."""
import argparse
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

from native_db import NativeDB
import timeline


def timed(fn, repeats=1):
    elapsed = []
    for _ in range(repeats):
        start = perf_counter_ns()
        result = fn()
        elapsed.append((perf_counter_ns() - start) / 1_000_000)
    return result, round(median(elapsed), 5)


def measure(path, expected):
    db = NativeDB(path, 'ro')
    try:
        db.begin()
        db.info()
        # Reset only this Linux reader's high-water mark after imports and open.
        # ru_maxrss can otherwise reflect the much larger database builder.
        def memory_kib(field):
            return next(int(line.split()[1]) for line in Path('/proc/self/status').read_text().splitlines()
                        if line.startswith(field + ':'))

        Path('/proc/self/clear_refs').write_text('5')
        baseline = memory_kib('VmRSS')
        count, count_ms = timed(lambda: timeline.node_count(db), 101)
        (page, _), first_ms = timed(lambda: timeline.node_page(db, limit=128), 21)
        visited, scan_ms = timed(lambda: sum(1 for _ in timeline.nodes(db)))
        checked, verify_ms = timed(lambda: db._call('check_timeline'))
        if not (count == expected == visited == checked and page[0][0] == count - 1
                and len(page) == min(count, 128)):
            raise RuntimeError('timeline mismatch')
        print(json.dumps(dict(nodes=count, count_ms=count_ms, first_page_ms=first_ms,
                              scan_ms=scan_ms, verify_ms=verify_ms,
                              baseline_kib=baseline, peak_growth_kib=memory_kib('VmHWM') - baseline)))
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sizes', type=int, nargs='+', default=[1000, 10000, 100000])
    parser.add_argument('--root', type=Path, default=Path('native/target'))
    parser.add_argument('--measure', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.measure:
        return measure(args.measure, args.sizes[0])
    if min(args.sizes) < 1:
        parser.error('sizes must be positive')
    args.root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.root) as tmp:
        path = Path(tmp) / 'bench.sqlite'
        previous = 0
        for size in sorted(set(args.sizes)):
            db = NativeDB(path, 'rw' if previous else 'rwc')
            try:
                with db:
                    db.begin(write=True)
                    if not previous:
                        db._call('start', save_id='bench', state=dict(step=0), summary={'timeline': {'step': 0}})
                    for i in range(max(1, previous), size):
                        db._call('commit', turn=dict(branch='main', expected=dict(head=i - 1, revision=i - 1),
                                                     request_id=str(i), summary={'timeline': {'step': i}}))
            finally:
                db.close()
            previous = size
            subprocess.run([sys.executable, '-B', __file__, '--measure', path, '--sizes', str(size)], check=True)


if __name__ == '__main__':
    main()
