"""Validate bench_cache output and calculate per-workload CSV summaries."""
import csv
from collections import defaultdict
from math import ceil
from pathlib import Path
import statistics
import struct
import sys


def read(path):
    with path.open(newline='') as source:
        yield from csv.DictReader(source)


def write(path, rows):
    with path.open('w', newline='') as sink:
        table = csv.DictWriter(sink, fieldnames=rows[0])
        table.writeheader()
        table.writerows(rows)


def summarize(root):
    weights = {(r['class'], r['items']): int(r['payload']) for r in read(root / 'weights.csv')}
    simulated, live, footprint = [], [], []
    for nodes in (100000, 1000000):
        trace = None
        for backend in ('sqlite', 'blobdb'):
            source = root / f'{backend}-{nodes}'
            data = (source / 'paths.bin').read_bytes()
            if trace is not None and trace != data:
                raise ValueError('backend traces disagree')
            trace = data
            sizes = [weights[r['class'], r['items']] for r in read(source / 'blocks.csv')]
            start = 0
            for r in read(source / 'phases.csv'):
                end = int(r['end']) * 4
                ids = {v & 0x7fffffff for v, in struct.iter_unpack('<I', data[start:end])}
                footprint.append(dict(backend=backend, nodes=nodes, phase=r['phase'],
                                      requests=(end-start)//4, distinct=len(ids),
                                      payload_bytes=sum(sizes[i] for i in ids),
                                      rss_delta_kib=int(r['rss_delta_kib'])))
                start = end
            if start != len(data):
                raise ValueError('truncated phase data')
            expected = {}
            groups = defaultdict(list)
            for r in read(source / 'replay.csv'):
                key = r['policy'], int(r['mib'])
                phase = r['phase']
                i = int(r['round'])
                if int(r['peak_bytes']) > key[1] * 2**20:
                    raise ValueError('budget exceeded')
                if phase == 'path':
                    expected[(*key, i)] = (r['misses'], r['read_bytes'])
                if phase in ('path', 'bfs', 'propagate') and not i:
                    phase += '_cold'
                if phase in ('switch', 'return') and not i:
                    phase += '_first'
                groups[(*key, phase)].append(r)
            for (policy, budget, phase), rows in groups.items():
                sums = {k: sum(int(r[k]) for r in rows) for k in (
                    'misses', 'read_bytes', 'accesses', 'load_proxy_ns', 'evictions',
                    'inspected', 'probe_inclusive_hits', 'replay_ns')}
                hits = sums['probe_inclusive_hits']
                simulated.append(dict(backend=backend, nodes=nodes, policy=policy, mib=budget,
                                      phase=phase, samples=len(rows), **sums,
                                      misses_per_sample=sums['misses']/len(rows),
                                      hit_pct=100*hits/(hits+sums['misses']),
                                      max_end_metadata=max(int(r['metadata']) for r in rows),
                                      ns_per_request=sums['replay_ns']/sums['accesses']))
            groups.clear()
            checked = set()
            for r in read(source / 'live.csv'):
                key = r['policy'], int(r['mib'])
                name = r['case']
                if name == 'path':
                    test = (*key, int(r['iteration']))
                    if expected[test] != (r['misses'], r['bytes']):
                        raise ValueError(f'{source} {test} live and replay differ')
                    checked.add(test)
                    if r['iteration'] == '0':
                        name = 'cold'
                groups[(*key, name)].append(r)
            if len(checked) != 48 or len(groups) != 32:
                raise ValueError(f'incomplete live matrix in {source}')
            for (policy, budget, name), rows in groups.items():
                if len(rows) != {'path': 5, 'cold': 1, 'scan': 4, 'interactive': 192}[name]:
                    raise ValueError('incorrect live sample count')
                ms = sorted(int(r['elapsed_ns'])/1e6 for r in rows)
                live.append(dict(backend=backend, nodes=nodes, policy=policy, mib=budget,
                                 workload=name, samples=len(rows), p50_ms=statistics.median(ms),
                                 p95_ms=ms[ceil(.95*len(ms))-1],
                                 avg_reads=statistics.mean(int(r['misses']) for r in rows),
                                 avg_bytes=statistics.mean(int(r['bytes']) for r in rows)))
    write(root / 'simulation.csv', simulated)
    write(root / 'latency.csv', live)
    write(root / 'footprint.csv', footprint)


if __name__ == '__main__':
    summarize(Path(sys.argv[1]))
