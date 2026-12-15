"""Real host, scheduler and graph-program integration with offline providers."""

from dataclasses import replace
import json
import sqlite3
import unittest

from runtime_v8 import Access
from runtime_v8.host import Contract as HostContract, Host, LocalProvider
from runtime_v8.persistent import Contract, PersistentRuntime
from runtime_v8.store import TimelineStore
from .test_compilation import approve, compile_fixture, fixture
from .test_graph_math import graph, plan
from .test_host import CAPS
from .test_persistent import reduce_record


class ExecutionTest(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        self.store = TimelineStore(db)

    def prepare(self, name, many=False, **opts):
        story, packages = fixture(name)
        if many:
            story['entities'] = [dict(id=f'unit{i}', preset='cognition.machine.with_estimates')
                                 for i in range(100)]
        ir, report = compile_fixture(story, packages)
        refs = frozenset((s['id'], s['gen']) for s in ir['meta_topology']['scopes'])
        access = Access(approve(ir), refs, refs)
        contracts = {key: Contract(ref, reduce_record) for ref, key in report['contracts'].items()}
        return PersistentRuntime.create(ir, lambda: access, self.store, contracts=contracts, **opts)

    def test_budget_and_host(self):
        inputs = []
        def generate(request):
            self.assertNotIn('delivery_token', request.input_json)
            evidence = json.loads(request.input_json)['stimuli'][0]
            inputs.append(evidence['alias'])
            return json.dumps(dict(text='estimated', evidence=[evidence['alias']]))
        contract = 'cognition.machine.Interpolation@1.0.0'
        host = Host(attest=lambda: replace(CAPS, max_timeout_ms=15000),
                    contracts={contract: HostContract('isolated', 'Interpolate the gap.')},
                    provider=LocalProvider(generate))
        initial = {f's{i}': dict(fields={'f3': 4, 'f4': 6}) for i in range(100)}
        runtime = self.prepare('storage', many=True, initial=initial)
        commands = [dict(scope=sid, op='invoke', rule='r0') for sid in initial]
        result = runtime.commit(commands, expected_revision=0, defer=True)
        self.assertEqual(result['queued'], 100)
        for i in range(10):
            self.assertEqual(len(runtime.drain(host)), 10)
            self.assertEqual(len(self.store.load('main')['execution']['pending']), 90 - i * 10)
        self.assertEqual(len(set(inputs)), 100)
        result = runtime.commit(commands[:1], expected_revision=runtime.revision, defer=True)
        self.assertEqual(result['queued'], 1)
        self.assertEqual(len(runtime.drain(host)), 1)

    def test_graph_and_idempotent_contributions(self):
        scope = {'id': 's0', 'gen': 1}
        selection = graph('ABC', [('A', 'B', 70), ('B', 'C', 50)])
        selection.update(scope=scope, type_version=1, anchors={}, dedup={}, boundary=[])
        contribution = dict(identity=dict(scope=scope, target={'id': 'A', 'gen': 1}, slot='value',
            source={'id': 'B', 'gen': 1}, event='e1', rule={'id': 'r', 'version': 1}, site='site'), payload=7)
        programs = {'s0': dict(
            lookup=dict(op='propagate', selector='f1', spec=plan(), limits=dict(
                max_nodes=5, max_bytes=8192, edge_types={'link': dict(propagation=dict(
                    enabled=True, weight=50, precision=100, bidirectional=False))})),
            score=dict(op='aggregate', records=[contribution, contribution], reducer='sum', options={},
                       max_bytes=4096, max_records=20),
            check=dict(op='rewrite', selector='f1', operations=[], limits=dict(max_nodes=5, max_bytes=8192)))}
        rt = self.prepare('storage', programs=programs, initial={'s0': {'selections': {'f1': {'graph': selection}}}})
        head = rt.head
        self.assertEqual(rt.recall('s0', 'lookup', {'A': 100})['values']['C'], 25)
        self.assertEqual(head, rt.head)
        op = dict(scope='s0', op='program', name='score')
        for rev in (0, 1):
            result = rt.commit([dict(op, name='check'), op], expected_revision=rev)
            self.assertEqual(result['events'][1]['result'], dict(value=7, added=1-rev))
        with self.assertRaises(PermissionError):
            rt.commit([op, dict(op, name='unknown')], expected_revision=2)
        self.assertEqual(rt.revision, 2)
