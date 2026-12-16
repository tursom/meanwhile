"""Linux resource use with multiple WorldStore handles in one reader process.

Run with the release python,lsm extension and engine/ on PYTHONPATH. A separate
writer creates independent stores so its allocations don't affect reader RSS.
"""
import argparse
from contextlib import closing, ExitStack
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
from time import perf_counter_ns

from bench_world_store import BACKENDS, command, payload, sample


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
    from native_story import Story

    for slot in range(slots):
        with closing(Story(root / str(slot), backend=backend, create=True)) as db:
            db._call('start', save_id=str(slot), state={'step': 0, 'page': None, 'pose': 0})
            for i in range(1, count + 1):
                result = json.loads(db._world.execute(command(case, i)))
                if not result['published'] or result['result']['node'] != i:
                    raise RuntimeError(result)
            if backend != 'sqlite':
                db._world.flush_lsm()


def measure(root, backend, sizes, case, count):
    from native_story import Story

    order = list(range(1, count + 1))
    random.Random(923).shuffle(order)
    baseline = resources()
    stages = []
    stores = []
    with ExitStack() as stack:
        for size in sizes:
            for slot in range(len(stores), size):
                db = stack.enter_context(closing(Story(root / str(slot), backend=backend)))
                info = db.info()
                if (info['save_id'] != str(slot) or
                        info['branches']['main'] != dict(head=count, revision=count)):
                    raise RuntimeError(info)
                stores.append(db)
            # Visit every historical value once per handle at this stage. The
            # second pass measures interleaved reads while all handles stay open.
            for i in order:
                expected = payload(case, i)
                for db in stores:
                    if db.read(i, 'page') != expected:
                        raise RuntimeError(f'warmup mismatch at node {i}')
            times = []
            for i in reversed(order):
                expected = payload(case, i)
                for db in stores:
                    start = perf_counter_ns()
                    value = db.read(i, 'page')
                    times.append(perf_counter_ns() - start)
                    if value != expected:
                        raise RuntimeError(f'read mismatch at node {i}')
            stages.append(dict(stores=size, reads=len(times), read_us=sample(times), **resources()))
    return dict(backend=backend, case=case, commits_per_store=count, baseline=baseline,
                stages=stages, closed=resources())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('native/target'))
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
