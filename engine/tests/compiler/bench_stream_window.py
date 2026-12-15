"""Repeatable window-only preview benchmark, separate wall-time and allocation trials."""

import gc
from statistics import median
from time import perf_counter_ns
import tracemalloc

from runtime import Runtime
from .test_stream_window import mode
from .test_window_slicing import WindowFixture


def measure(run, expected):
    if run() != expected:
        raise AssertionError('preview changed')
    times, peaks = [], []
    for _ in range(7):
        gc.collect()
        start = perf_counter_ns()
        for _ in range(5):
            run()
        times.append((perf_counter_ns() - start) / 5e6)
    for _ in range(5):
        gc.collect()
        tracemalloc.start()
        try:
            run()
            peaks.append(tracemalloc.get_traced_memory()[1] / 1024)
        finally:
            tracemalloc.stop()
    return median(times), median(peaks)


def benchmark(count):
    fixture = WindowFixture()
    fixture.powers = tuple(100 - (i * 17 % count) for i in range(count))
    fixture.assemble(visit_limit=count, maximum=5)
    seed = {source: dict(fields=fixture.assign(i, p)['fields'])
            for i, (source, p) in enumerate(zip(fixture.sources, fixture.powers, strict=True))}
    rt = Runtime(fixture.ir, lambda: fixture.access, initial=seed)
    commands = [fixture.window(range(count))]

    def run():
        return rt.preview(commands)

    expected = run()
    for name in ('whole', 'sliced', 'stream', 'reuse'):
        with mode(name, width=4):
            ms, kib = measure(run, expected)
            print(f'{count:3} {name:8} {ms:8.3f} {kib:9.1f}')


if __name__ == '__main__':
    print('  N mode           ms  peak KiB')
    for n in (8, 32, 64):
        benchmark(n)
