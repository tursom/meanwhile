"""Benchmark v2 apply/query on private disk stores, one process per workload.

The release Rust example also loads the deterministic corpus below via runpy,
without a Python extension or any project packages installed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import sys
import tempfile
from time import perf_counter_ns


BACKENDS = ('sqlite', 'blobdb')
CASES = {'story': 100, 'turn': 2000, 'large': 1000, 'bulk': 1024}


def digest(i):
    return hashlib.shake_256(str(i).encode()).hexdigest(48)


def draft(i):
    rng = random.Random(i)
    return dict(input='观察', narration=''.join(chr(rng.randrange(0x4e00, 0x9fa5)) for _ in range(600)),
                minutes=1, changes={'characters': {'anna': {'pose': f'坐在窗边，翻到第{i}页。'}}})


def payload(case, i):
    if case == 'bulk':
        # 16 directories of 64 unique leaves. Each exceeds the 4096 B packing limit.
        return {str(g): {str(j): digest(i * 1024 + g * 64 + j) for j in range(64)} for g in range(16)}
    if case == 'large':
        return hashlib.shake_256(str(i).encode()).hexdigest(32768)
    return draft(i)['narration']


def command(case, i):
    body = payload(case, i)
    text = body if case == 'turn' else f'第{i}步'
    return json.dumps(dict(op='commit', turn=dict(
        branch='main', expected=dict(head=i - 1, revision=i - 1), request_id=str(i),
        edits=[dict(op='set', path=['page'], value=body),
               dict(op='set', path=['pose'], value=i),
               dict(op='set_private', path=['last'], value=i)],
        result=dict(rendered=text, text=f'{i}\n{text}\n'))), ensure_ascii=False)


def sample(times):
    values = sorted(times)
    return {f'p{p}': round(values[(len(values) * p - 1) // 100] / 1000, 2) for p in (50, 95, 99)}


def write_bytes():
    for line in Path('/proc/self/io').read_text().splitlines():
        if line.startswith('write_bytes:'):
            return int(line.split()[1])
    raise RuntimeError('Linux process I/O counters unavailable')


def page(case, i):
    if case == 'story':
        turn = draft(i)
        return turn['narration'], turn['changes']['characters']['anna']['pose']
    return payload(case, i), str(i)


def worker(path, backend, case, count, reads):
    from tools import store_workload as workload

    nodes = [f'{n // 64}/{n % 64}' for n in range(1024)] if case == 'bulk' else ['page']
    with workload.opened(path, backend, create=True, nodes=nodes) as db:
        writes = []
        logical = 0
        io_start = write_bytes()
        for i in range(1, count + 1):
            if case == 'bulk':
                commands = [workload.write_page(f'{g}/{j}', value, str(i))
                            for g, leaves in payload(case, i).items() for j, value in leaves.items()]
                request = workload.batch(i, str(i), commands)
            else:
                request = workload.request(i, str(i), *page(case, i), echo=case != 'large')
            logical += len(workload.msgpack.packb(request, use_bin_type=True))
            t = perf_counter_ns()
            result = db.apply('bench', request)
            writes.append(perf_counter_ns() - t)
            workload.check_commit(result, i + 1)
        t = perf_counter_ns()
    close_ms = (perf_counter_ns() - t) / 1e6
    io = write_bytes() - io_start
    files = [p for p in path.parent.rglob('*') if p.is_file()]
    allocated = sum(p.stat().st_blocks * 512 for p in files)
    t = perf_counter_ns()
    with workload.opened(path, backend) as db:
        info = db.manage('bench', {'cmd': 'list_branches'})
        reopen_ms = (perf_counter_ns() - t) / 1e6
        if info['branches'] != {'main': count + 1}:
            raise RuntimeError(info)
        rng = random.Random(923)
        timings = []
        for _ in range(reads):
            i = rng.randint(1, count)
            if case == 'bulk':
                n = rng.randrange(1024)
                query = workload.query(i + 1, nodes[n])
                expected = digest(i * 1024 + n), str(i)
            else:
                query = workload.query(i + 1)
                expected = page(case, i)
            t = perf_counter_ns()
            value = db.query('bench', query)
            timings.append(perf_counter_ns() - t)
            workload.check_page(value, i + 1, *expected)
        if db.apply('bench', request) != {**result, 'replayed': True}:
            raise RuntimeError('receipt mismatch')
    return dict(backend=backend, case=case, commits=count, reads=reads, write_us=sample(writes),
                read_us=sample(timings), commits_per_s=round(count * 1e9 / sum(writes), 2),
                request_bytes=logical or None, process_write_bytes=io, allocated_bytes=allocated,
                peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                flush_close_ms=round(close_ms, 2), reopen_ms=round(reopen_ms, 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/var/tmp'))
    parser.add_argument('--backends', nargs='+', choices=BACKENDS, default=BACKENDS)
    parser.add_argument('--cases', nargs='+', choices=CASES, default=list(CASES))
    parser.add_argument('--count', type=int)
    parser.add_argument('--reads', type=int, default=1000)
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(args.repeat, args.reads, args.count if args.count is not None else 1) <= 0:
        parser.error('counts must be positive')
    args.root.mkdir(exist_ok=True, parents=True)
    if args.worker:
        with tempfile.TemporaryDirectory(dir=args.root) as temp:
            case = args.cases[0]
            result = worker(Path(temp) / 'slot', args.backends[0], case, args.count or CASES[case], args.reads)
        print(json.dumps(result))
        return
    for run in range(args.repeat):
        for case in args.cases:
            for backend in (args.backends if run % 2 == 0 else reversed(args.backends)):
                cmd = [sys.executable, '-B', __file__, '--worker', '--root', os.fspath(args.root),
                       '--backends', backend, '--cases', case, '--count', str(args.count or CASES[case]),
                       '--reads', str(args.reads)]
                row = json.loads(subprocess.check_output(cmd))
                print(json.dumps(dict(run=run + 1, **row)), flush=True)


if __name__ == '__main__':
    if not __package__:
        from launch import as_module
        as_module(__file__)
    main()
