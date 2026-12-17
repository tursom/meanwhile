"""Compare ADJ-06 layouts. Usage: python3 compare.py RESULTS_DIRECTORY"""
import csv
import json
from pathlib import Path
from statistics import mean
import sys


def load(directory):
    groups = {}
    digests = {}
    for path in sorted(directory.glob('*.json')):
        data = json.loads(path.read_bytes())
        rows = data['results']
        init, = [r for r in rows if r['case'] == 'populate']
        writes, = [r for r in rows if r['case'] == 'write']
        key = (init['backend'], data['nodes'], data['degree'], init['cache_generation'], data['samples'])
        layouts = groups.setdefault(key, {})
        layout = init['layout']
        if layout in layouts:
            raise ValueError(f'{path}: duplicate layout for {key}')
        queries = {}
        for r in rows:
            assert r['layout'] == layout and r['backend'] == key[0], path
            if r['case'] in ('populate', 'write'):
                continue
            assert len(r['latency_ns']) == data['samples']
            assert r['hits'] == sum(data['degree'] ** i for i in range(5))
            workload = (r['op'], r['guard'], r['allowed_tags'])
            identity = (data['nodes'], data['degree'], workload)
            if digests.setdefault(identity, r['result_sha256']) != r['result_sha256']:
                raise ValueError(f'{path}: traversal mismatch for {workload}')
            queries[workload + (r['case'],)] = r
        assert len(queries) == (4 if key[0] == 'memory' else 12), path
        assert len(writes['write_bytes']) == 10, path
        layouts[layout] = (queries, init, writes, data['peak_rss_kib'])
    return groups


def compare(groups):
    queries, stores = [], []
    for (backend, n, degree, capacity, samples), layouts in groups.items():
        baseline = layouts['base'][0]
        for layout, (rows, init, writes, rss) in layouts.items():
            assert rows.keys() == baseline.keys()
            key = dict(backend=backend, nodes=n, degree=degree, capacity=capacity, samples=samples, layout=layout)
            stores.append(dict(**key, peak_rss_kib=rss, disk_bytes=init['disk_bytes'],
                               initial_cas_bytes=sum(init['write_bytes']), patch_bytes=writes['patch_bytes'],
                               average_cas_write=mean(writes['write_bytes']), write_p50_ms=writes['p50_ns']/1e6))
            for workload, r in rows.items():
                blocks = r.get('blocks', {})
                queries.append(dict(**key, op=r['op'], guard=int(r['guard']), tags=int(r['allowed_tags']),
                                    state=r['case'], p50_ms=r['p50_ns']/1e6, p95_ms=r['p95_ns']/1e6,
                                    speedup=baseline[workload]['p50_ns']/r['p50_ns'],
                                    reads=mean(r['read_blocks']), bytes=mean(r['read_bytes']),
                                    transactions=r.get('transactions', 0)/samples,
                                    evictions=r.get('evictions', 0)/samples,
                                    radix_leaf_reads=blocks.get('radix_leaf', {}).get('reads', 0)/samples,
                                    radix_leaf_bytes=blocks.get('radix_leaf', {}).get('bytes', 0)/samples,
                                    result_sha256=r['result_sha256']))
    return queries, stores


if __name__ == '__main__':
    root = Path(sys.argv[1])
    results = compare(load(root))
    for name, records in zip(('queries.csv', 'stores.csv'), results):
        with (root/name).open('w', newline='') as out:
            writer = csv.DictWriter(out, fieldnames=records[0].keys())
            writer.writeheader()
            writer.writerows(records)
        print(name, len(records))
