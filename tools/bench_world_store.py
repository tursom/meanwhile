"""Run each storage workload in a fresh process and a new, private disk directory."""
import argparse
from contextlib import closing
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


BACKENDS = ('sqlite', 'rocksdb', 'blobdb', 'fjall', 'fjall-blob')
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


def worker(path, backend, case, count, reads):
    from native_story import Story

    with closing(Story(path, backend=backend, create=True)) as db:
        if case == 'story':
            db.start(story_id='old-town', seed=19)
        else:
            db._call('start', save_id='test', state={'step': 0, 'page': None, 'pose': 0})
        writes = []
        logical = 0
        io_start = write_bytes()
        for i in range(1, count + 1):
            if case == 'story':
                turn = draft(i)
                pos = dict(head=i - 1, revision=i - 1)
                t = perf_counter_ns()
                result = db.play(turn, branch='main', expected=pos, request_id=str(i))
                writes.append(perf_counter_ns() - t)
            else:
                request = command(case, i)
                logical += len(request.encode())
                t = perf_counter_ns()
                response = db._world.execute(request)
                writes.append(perf_counter_ns() - t)
                result = json.loads(response)
            if not result['published'] or result['result']['node'] != i:
                raise RuntimeError(result)
        t = perf_counter_ns()
        if backend != 'sqlite':
            db._world.flush_lsm()
    close_ms = (perf_counter_ns() - t) / 1e6
    io = write_bytes() - io_start
    files = [p for p in path.parent.rglob('*') if p.is_file()]
    allocated = sum(p.stat().st_blocks * 512 for p in files)
    t = perf_counter_ns()
    with closing(Story(path, backend=backend)) as db:
        info = db.info()
        reopen_ms = (perf_counter_ns() - t) / 1e6
        if info['branches']['main'] != dict(head=count, revision=count):
            raise RuntimeError(info)
        rng = random.Random(923)
        timings = []
        for _ in range(reads):
            i = rng.randint(1, count)
            if case == 'story':
                keys, expected = ['characters', 'anna', 'pose'], f'坐在窗边，翻到第{i}页。'
            elif case == 'bulk':
                n = rng.randrange(1024)
                keys, expected = ['page', str(n // 64), str(n % 64)], digest(i * 1024 + n)
            else:
                keys, expected = ['page'], payload(case, i)
            t = perf_counter_ns()
            value = db.read(i, *keys)
            timings.append(perf_counter_ns() - t)
            if value != expected:
                raise RuntimeError((i, keys))
        if db._call('receipt', request_id=str(count))['node'] != count:
            raise RuntimeError('receipt mismatch')
    return dict(backend=backend, case=case, commits=count, reads=reads, write_us=sample(writes),
                read_us=sample(timings), commits_per_s=round(count * 1e9 / sum(writes), 2),
                request_bytes=logical or None, process_write_bytes=io, allocated_bytes=allocated,
                peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                flush_close_ms=round(close_ms, 2), reopen_ms=round(reopen_ms, 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('native/target'))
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
    main()
