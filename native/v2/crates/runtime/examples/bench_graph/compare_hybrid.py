"""Validate --scenario hybrid output and compare each run to a matching base."""
import csv
import json
import sys
from itertools import product
from pathlib import Path
from statistics import mean


TRAVERSALS = [(direction, op, guard) for direction in ('incoming', 'outgoing')
              for op, guard in [('bfs', False), ('bfs', True), ('shortest_path', True)]]
WORK = TRAVERSALS + [('none', 'read_edge', False)]


def load(root):
    groups, answers = {}, {}
    for path in sorted(root.glob('*.json')):
        data = json.loads(path.read_bytes())
        rows = data['results']
        init, = [r for r in rows if r['case'] == 'populate']
        backend, layout, rounds = (init[k] for k in ('backend', 'layout', 'append_rounds'))
        nodes, degree, samples = (data[k] for k in ('nodes', 'degree', 'samples'))
        key = backend, nodes, degree, rounds, init['cache_generation'], samples
        layouts = groups.setdefault(key, {})
        if layout in layouts or init['edges'] != nodes * degree or init['final_edges'] != nodes * degree + 32 * rounds:
            raise ValueError(f'{path}: duplicate or invalid graph')
        queries, writes = {}, {}
        expected_writes = {'replace_edge': 32}
        if rounds:
            expected_writes['append_edge'] = 32 * rounds
        states = ['resident'] if backend == 'memory' else ['resident', 'cold', 'warm']
        for r in rows:
            if (r['scenario'], r['layout'], r['backend'], r['append_rounds']) != ('hybrid', layout, backend, rounds):
                raise ValueError(f'{path}: mismatched configuration')
            case = r['case']
            if case == 'populate':
                continue
            op = r['op']
            count = expected_writes[op] if case == 'write' else samples
            if any(len(r[k]) != count for k in ('latency_ns', 'read_bytes', 'read_blocks', 'write_bytes')):
                raise ValueError(f'{path}: incomplete {op} series')
            if case == 'write':
                if op in writes or r['rounds'] != count:
                    raise ValueError(f'{path}: unexpected {op} count')
                writes[op] = r
                continue
            work = (r['direction'], op, r['guard'])
            point = op == 'read_edge'
            if r['allowed_tags'] != r['guard'] or r['hops'] != (0 if point else 4) or (work, case) in queries:
                raise ValueError(f'{path}: unexpected {work} configuration')
            identity = nodes, degree, rounds, work
            answer = r['hits'], r['result_sha256'], r.get('point_seed')
            if (point and r['hits'] != 64) or answers.setdefault(identity, answer) != answer:
                raise ValueError(f'{path}: result mismatch for {work}')
            queries[work, case] = r
        if queries.keys() != set(product(WORK, states)) or writes.keys() != expected_writes.keys():
            raise ValueError(f'{path}: incomplete workload')
        layouts[layout] = queries, init, writes, data['peak_rss_kib']
    if not groups:
        raise ValueError(f'{root}: no JSON files')
    return groups


def compare(groups):
    queries, stores = [], []
    for (backend, n, degree, rounds, capacity, samples), layouts in groups.items():
        baseline = layouts['base'][0]
        for layout, (reads, init, writes, peak) in layouts.items():
            key = dict(backend=backend, nodes=n, degree=degree, append_rounds=rounds,
                       cache_generation=capacity, samples=samples, layout=layout)
            store = dict(**key, peak_rss_kib=peak, disk_bytes=init['disk_bytes'],
                         initial_cas_bytes=sum(init['write_bytes']), final_edges=init['final_edges'])
            for op in ('append_edge', 'replace_edge'):
                w = writes.get(op)
                store[op + '_bytes'] = mean(w['write_bytes']) if w else None
                store[op + '_amplification'] = w['write_amplification'] if w else None
                store[op + '_p50_ms'] = w['p50_ns'] / 1e6 if w else None
            stores.append(store)
            for (work, case), r in reads.items():
                direction, op, guard = work
                row = dict(**key, state=case, direction=direction, op=op, guard=int(guard), hits=r['hits'],
                           p50_ms=r['p50_ns'] / 1e6, p95_ms=r['p95_ns'] / 1e6,
                           speedup=baseline[work, case]['p50_ns'] / r['p50_ns'],
                           reads=mean(r['read_blocks']), bytes=mean(r['read_bytes']),
                           transactions=r['transactions'] / samples, result_sha256=r['result_sha256'])
                for block in ('radix_leaf', 'owned_page', 'reverse_page', 'compact_page'):
                    row[block + '_reads'] = r['blocks'].get(block, {}).get('reads', 0) / samples
                queries.append(row)
    return queries, stores


if __name__ == '__main__':
    root = Path(sys.argv[1])
    for name, rows in zip(('queries.csv', 'stores.csv'), compare(load(root))):
        with (root / name).open('w', newline='') as out:
            writer = csv.DictWriter(out, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        print(name, len(rows))
