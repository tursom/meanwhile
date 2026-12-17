"""Linux resource use with multiple v2 handles in one reader process.

A separate writer creates independent stores so its allocations don't affect reader RSS.
"""
import argparse
from contextlib import ExitStack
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
from tools.bench_world_store import BACKENDS, page, sample


def resources():
    memory = {}
    for line in Path('/proc/self/smaps_rollup').read_text().splitlines():
        if line.startswith(('Rss:', 'Private_Clean:', 'Private_Dirty:')):
            field, value, _ = line.split()
            memory[field] = int(value)
    # Listing /proc/self/fd includes the descriptor for the directory itself.
    return dict(rss_kib=memory['Rss:'], private_kib=memory['Private_Clean:'] + memory['Private_Dirty:'],
                threads=len(list(Path('/proc/self/task').iterdir())),
                fds=len(list(Path('/proc/self/fd').iterdir())) - 1)


def build(root, backend, slots, case, count):
    for slot in range(slots):
        with workload.opened(root / str(slot), backend, create=True, nodes=[str(slot)]) as db:
            for i in range(1, count + 1):
                req = workload.request(i, str(i), *page(case, i), slot=str(slot), echo=case == 'turn')
                workload.check_commit(db.apply('bench', req), i + 1)


def measure(root, backend, sizes, case, count):
    order = list(range(1, count + 1))
    random.Random(923).shuffle(order)
    baseline = resources()
    stages = []
    stores = []
    with ExitStack() as stack:
        for size in sizes:
            for slot in range(len(stores), size):
                db = stack.enter_context(workload.opened(root / str(slot), backend))
                info = db.manage('bench', {'cmd': 'list_branches'})
                if info['branches'] != {'main': count + 1}:
                    raise RuntimeError(info)
                stores.append(db)
            # Visit every historical value once per handle at this stage. The
            # second pass measures interleaved reads while all handles stay open.
            for i in order:
                expected = page(case, i)
                for slot, db in enumerate(stores):
                    value = db.query('bench', workload.query(i + 1, str(slot)))
                    workload.check_page(value, i + 1, *expected)
            times = []
            for i in reversed(order):
                expected = page(case, i)
                for slot, db in enumerate(stores):
                    query = workload.query(i + 1, str(slot))
                    start = perf_counter_ns()
                    value = db.query('bench', query)
                    times.append(perf_counter_ns() - start)
                    workload.check_page(value, i + 1, *expected)
            stages.append(dict(stores=size, reads=len(times), read_us=sample(times), **resources()))
    return dict(backend=backend, case=case, commits_per_store=count, baseline=baseline,
                stages=stages, closed=resources())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/var/tmp'))
    parser.add_argument('--backends', nargs='+', choices=BACKENDS, default=BACKENDS)
    parser.add_argument('--sizes', nargs='+', type=int, default=[1, 4, 8, 16])
    parser.add_argument('--case', choices=('turn', 'large'), default='large')
    parser.add_argument('--count', type=int, default=128)
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--worker', choices=('build', 'measure'), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(args.count, args.repeat, *args.sizes) < 1 or args.sizes != sorted(set(args.sizes)):
        parser.error('counts must be positive and sizes strictly increasing')
    if args.worker == 'build':
        build(args.root, args.backends[0], args.sizes[-1], args.case, args.count)
        return
    if args.worker == 'measure':
        print(json.dumps(measure(args.root, args.backends[0], args.sizes, args.case, args.count)))
        return
    args.root.mkdir(parents=True, exist_ok=True)
    for backend in args.backends:
        with tempfile.TemporaryDirectory(dir=args.root) as root:
            cmd = [sys.executable, '-B', __file__, '--root', root, '--backends', backend,
                   '--case', args.case, '--count', str(args.count), '--sizes', *map(str, args.sizes),
                   '--worker']
            subprocess.run([*cmd, 'build'], check=True)
            for run in range(1, args.repeat + 1):
                result = json.loads(subprocess.check_output([*cmd, 'measure']))
                print(json.dumps(dict(run=run, **result)), flush=True)


if __name__ == '__main__':
    main()
