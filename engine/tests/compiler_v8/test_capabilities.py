"""Host examples and adversarial SG-01/02/08 checks against compiled artifacts."""

from concurrent.futures import ThreadPoolExecutor
import json
import unittest

from compiler_v8 import VerifierError, canonical, verify
from runtime_v8 import Runtime
from runtime_v8.capabilities import Approvals, Authority, BudgetExceeded

from .test_compilation import approve, compile_fixture, fixture


VISION = dict(arbitration='a0', values={'m1': 100}, held=0)
SAMPLE = [({'f0': 28, 'f1': 15, 'f2': 9}, {})]
WINDOW = dict(scope='s2', op='window', routes=[1], arbitration='a0')


def endpoints(a, i, **kwargs):
    a.mount(i)
    out = a.grant('sender', 'PROJECT_OUT', route=i, **kwargs)
    inc = a.grant('receiver', 'INGEST', route=i)
    return {out: 'sender', inc: 'receiver'}


def local(a, sid='s2'):
    return {a.grant('receiver', right, sid): 'receiver' for right in ('READ', 'TRANSFORM')}


class CapabilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ir, _ = compile_fixture(*fixture('redstone'))

    def setUp(self):
        self.a = Authority(self.ir, approve(self.ir))

    def test_admission_is_not_access(self):
        denied = approve(self.ir)
        denied.grants.clear()
        with self.assertRaises(VerifierError):
            Authority(self.ir, denied)
        session = self.a.bind({})
        access = session()
        self.assertFalse(access.routes or access.read or access.write)
        access.trust.grants.clear()
        verify(self.ir, session().trust)
        rt = Runtime(self.ir, session)
        for name in ('s0', 'missing'):
            with self.assertRaisesRegex(PermissionError, '^scope access denied$'):
                rt.view(name)

    def test_sg01_nested_does_not_grant_either_endpoint(self):
        a = self.a
        parent = endpoints(a, 0)
        a.attach('NestedIn', 's2', 's1')
        a.attach('OwnedBy', 's2', 's0', anchor=('private', 1))
        a.attach('ControlledBy', 's2', 's0')
        with self.assertRaises(PermissionError):
            a.attach('NestedIn', 's1', 's2')
        with self.assertRaises(PermissionError):
            a.grant('sender', 'PROJECT_OUT', route=1)
        grant = a.grant('observer', 'META_READ', 's2')
        session = a.bind(parent | {grant: 'observer'})
        self.assertNotIn('private', str(session.meta('s2')))
        with self.assertRaises(PermissionError):
            session.meta('s0')
        self.assertFalse(session().read)
        child = endpoints(a, 1)
        for partial in ({}, *({k: v} for k, v in child.items())):
            with self.assertRaises(PermissionError):
                a.bind(parent | partial).pipeline().project(1, SAMPLE, **VISION)
        rt = a.bind(parent | child | local(a)).runtime(initial={'s0': dict(fields=SAMPLE[0][0])})
        self.assertTrue(rt.commit([WINDOW], expected_revision=0)['published'])
        with self.assertRaises(PermissionError):
            rt.view('s0')

    def test_attach_pins_both_generations_without_transferring_rights(self):
        a = self.a
        cap = a.grant_attach('operator', 'ControlledBy', 's1', 's0', anchor=('one', 1))
        session = a.bind({cap: 'operator'})
        other = a.attach('ControlledBy', 's1', 's0', anchor=('two', 1))
        edge = session.attach('s1')
        with self.assertRaises(PermissionError):
            session.detach('s1', other)
        with self.assertRaises(PermissionError):
            session.runtime().view('s1')
        session.detach('s1', edge)
        a.retire('s0')
        a.create('s0', 'b0')
        with self.assertRaises(PermissionError):
            session.attach('s1')

    def test_wrong_caller_direction_anchor_and_rebuilt_mount(self):
        a = self.a
        left = a.mount(1, anchor=('actor', 1))
        right = a.mount(1, anchor=('actor', 2))
        with self.assertRaises(PermissionError):
            a.grant('receiver', 'PROJECT_OUT', route=1, mount=left)
        out = a.grant('sender', 'PROJECT_OUT', route=1, mount=left)
        with self.assertRaises(PermissionError):
            a.bind({out: 'receiver'})
        wrong = a.grant('receiver', 'INGEST', route=1, mount=right)
        self.assertFalse(a.bind({out: 'sender', wrong: 'receiver'})().routes)
        inc = a.grant('receiver', 'INGEST', route=1, mount=left)
        session = a.bind({out: 'sender', inc: 'receiver'})
        self.assertTrue(session().routes)
        a.detach(left)
        a.mount(1, anchor=('actor', 1))
        self.assertFalse(session().routes)

    def test_lifecycle_and_frozen_read_only(self):
        a = self.a
        session = a.bind(endpoints(a, 1) | local(a))
        rt = session.runtime(initial={'s0': dict(fields=SAMPLE[0][0])})
        before = rt.view('s2')
        a.freeze('s2')
        self.assertEqual(rt.view('s2'), before)
        with self.assertRaises(PermissionError):
            rt.commit([WINDOW], expected_revision=0)
        a.archive('s2')
        with self.assertRaises(PermissionError):
            rt.view('s2')
        a.restore('s2')
        self.assertFalse(session().write)
        a.resume('s2')
        a.archive('s0')
        self.assertFalse(session().routes)
        a.restore('s0')
        self.assertTrue(rt.commit([WINDOW], expected_revision=0)['published'])

    def test_frozen_delivery_waits_and_rechecks_at_resume(self):
        a = self.a
        pair = endpoints(a, 1)
        pipe = a.bind(pair).pipeline()
        for revoke in (False, True):
            ticket = pipe.project(1, SAMPLE, **VISION)
            a.freeze('s2')
            with self.assertRaises(PermissionError):
                pipe.deliver(ticket, target='s2')
            if revoke:
                a.revoke(next(iter(pair)))
            a.resume('s2')
            if revoke:
                with self.assertRaises(PermissionError):
                    pipe.deliver(ticket, target='s2')
            else:
                self.assertEqual(pipe.deliver(ticket, target='s2')['samples'][0]['score'], 43)

    def test_delegation_only_narrows(self):
        a = self.a
        edge = a.attach('NestedIn', 's2', 's1')
        root, inc = endpoints(a, 1, delegable=True, until=8, limits={'max_nodes': 4})
        for options in (dict(until=9), dict(limits={'max_nodes': 5}), dict(fields=['f3']),
                        dict(limits={'max_depth': True}), dict(conditions=['missing'])):
            with self.assertRaises(PermissionError):
                a.delegate(root, 'next', by='sender', **options)
        with self.assertRaises(PermissionError):
            a.delegate(inc, 'next', by='receiver')
        with self.assertRaises(PermissionError):
            a.delegate(root, 'next', by='receiver')
        child = a.delegate(root, 'next', by='sender', until=7, fields=['f0', 'f1'],
                           conditions=[edge], delegable=True)
        leaf = a.delegate(child, 'last', by='next')
        session = a.bind({leaf: 'last', inc: 'receiver'})
        self.assertFalse(session().routes)  # unmodified IR would expose f2
        pipe = session.pipeline()
        ticket = pipe.project(1, SAMPLE, **VISION)
        sample = pipe.deliver(ticket, target='s2')['samples'][0]
        self.assertEqual(sample['fields'], {'f0': 28, 'f1': 15})
        a.detach(edge)
        a.attach('NestedIn', 's2', 's1')
        with self.assertRaises(PermissionError):
            pipe.project(1, SAMPLE, **VISION)
        a.advance(8)
        with self.assertRaises(PermissionError):
            a.bind({root: 'sender'})

    def test_sg02_filter_before_competition_and_unlinkable_aliases(self):
        ir, _ = compile_fixture(*fixture('reports'))
        a = Authority(ir, approve(ir))
        session = a.bind(endpoints(a, 0, limits={'max_nodes': 2}))
        before = a.export()

        def sample(rows):
            pipe = session.pipeline()
            snapshots = [({'f0': level, 'f1': score, 'f2': secret, 'origin_cid': 'never',
                           'id': identity}, {}) for level, score, secret, identity in rows]
            ticket = pipe.project(0, snapshots, arbitration='a0', values={'m1': 1}, held=[])
            got = pipe.deliver(ticket, target='s2')
            with self.assertRaises(PermissionError):
                pipe.deliver(ticket, target='s2')
            self.assertEqual(len(got['accepted']), 1)
            alias = got['accepted'][0].pop('alias')
            return alias, got

        first, result = sample([(2, 72, 999, 'A'), (1, 75, 321, 'B')])
        second, changed = sample([(1, 75, 997, 'A'), (5, 100, 111, 'hidden'), (2, 72, 123, 'Z')])
        self.assertEqual(changed, result)
        self.assertNotEqual(first, second)
        self.assertEqual(result, dict(held=[], free=0, accepted=[dict(fields={'f1': 75}, score=75,
                                                                      level='l0', cost=1)]))
        self.assertEqual(before, a.export())

    def test_sg02_hidden_changes_do_not_change_runtime_trigger(self):
        story, packages = fixture('redstone')
        packages[-1]['slots'].append(dict(id='hidden_identity', kind='Text'))
        ir, report = compile_fixture(story, packages)
        hidden = report['instances']['reality']['slots']['hidden_identity']
        a = Authority(ir, approve(ir))
        session = a.bind(endpoints(a, 1) | local(a))
        results = []
        for identity in ('secret-A', 'secret-B'):
            fields = {'f0': 88, 'f1': 85, 'f2': 9, hidden: identity}
            rt = session.runtime(initial={'s0': dict(fields=fields)})
            results.append(rt.preview([WINDOW]))
            self.assertNotIn(identity, str(results[-1]))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0]['pending']['execution'], 'isolated')

    def test_sg08_revocation_is_transitive_and_local_facts_survive(self):
        a = self.a
        root, inc = endpoints(a, 1, delegable=True)
        child = a.delegate(root, 'proxy', by='sender', delegable=True)
        leaf = a.delegate(child, 'sender', by='proxy')
        calls = {leaf: 'sender', inc: 'receiver'} | local(a)
        session = a.bind(calls)
        rt = session.runtime(initial={'s0': dict(fields=SAMPLE[0][0])})
        rt.commit([WINDOW], expected_revision=0)
        landed = rt.view('s2')['windows']
        pipe = session.pipeline()
        ticket = pipe.project(1, SAMPLE, **VISION)
        saved = a.export()
        fork = a.fork()
        fork_session = fork.bind(calls)
        a.revoke(root)
        self.assertFalse(fork_session().routes)
        with self.assertRaises(PermissionError):
            pipe.deliver(ticket, target='s2')
        with self.assertRaises(PermissionError):
            rt.commit([WINDOW], expected_revision=1)
        # A stale channel must not poison the rest of the approved plan.
        rt.commit([dict(scope='s2', op='advance', metric='m0', delta=1)], expected_revision=1)
        self.assertEqual(rt.view('s2')['windows'], landed)
        restored = Authority.from_export(self.ir, approve(self.ir), json.dumps(saved),
                                         expected_digest=canonical.digest(saved),
                                         approvals=Approvals(json.loads(json.dumps(a.approvals.export()))))
        with self.assertRaises(PermissionError):
            restored.bind(calls)

    def test_sg08_rewind_fork_json_and_generation_barriers(self):
        a = self.a
        calls = endpoints(a, 1)
        session = a.bind(calls)
        data = a.export()
        cid = canonical.digest(data)
        pipe = session.pipeline()
        ticket = pipe.project(1, SAMPLE, **VISION)
        fork = a.fork()
        other = fork.bind(calls).pipeline()
        for fake in (ticket, {}, 'out1'):
            with self.assertRaises(PermissionError):
                other.deliver(fake, target='s2')
        a.rewind(data, expected_digest=cid)
        with self.assertRaises(PermissionError):
            session()
        with self.assertRaises(PermissionError):
            pipe.deliver(ticket, target='s2')
        self.assertTrue(a.bind(calls)().routes)
        locked = Authority.from_export(self.ir, approve(self.ir), data, expected_digest=cid)
        with self.assertRaises(PermissionError):
            locked.bind(calls)
        data['tick'] += 1
        with self.assertRaises(PermissionError):
            a.rewind(data, expected_digest=cid)
        session = a.bind(calls)
        pipe = session.pipeline()
        ticket = pipe.project(1, SAMPLE, **VISION)
        a.retire('s0')
        self.assertEqual(a.create('s0', 'b0'), ('s0', 2))
        route = a.wire(1, 's0', 's2')
        fresh = a.bind(endpoints(a, route))
        self.assertFalse(session().routes or fresh().routes)
        with self.assertRaises(PermissionError):
            pipe.deliver(ticket, target='s2')
        new = fresh.pipeline()
        self.assertTrue(new.deliver(new.project(route, SAMPLE, **VISION), target='s2')['samples'])

    def test_shared_hard_budgets_parallel_siblings_and_runtime(self):
        size = len(canonical.canonical_bytes(SAMPLE[0][0]))
        for limit in (dict(max_nodes=1), dict(max_depth=1), dict(max_bytes=size)):
            a = Authority(self.ir, approve(self.ir))
            session = a.bind(endpoints(a, 1, limits=limit) | local(a))
            pipe = session.pipeline()

            def attempt(_):
                try:
                    return pipe.project(1, SAMPLE, **VISION)
                except BudgetExceeded:
                    return None

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(attempt, range(2))).count(None), 1)
            rt = session.runtime(initial={'s0': dict(fields=SAMPLE[0][0])})
            with self.assertRaises(BudgetExceeded):
                rt.commit([WINDOW, WINDOW], expected_revision=0)
            self.assertEqual(rt.revision, 0)

    def test_cross_layer_cycles_and_ancestor_recheck(self):
        for cycle in (False, True):
            a = Authority(self.ir, approve(self.ir))
            down = a.wire(1, 's1', 's2')
            up = a.wire(0, 's2', 's1', allow_cycle=cycle)
            first = endpoints(a, down)
            session = a.bind(first | endpoints(a, up))
            pipe = session.pipeline()
            parent = pipe.project(down, SAMPLE, **VISION)
            pipe.deliver(parent, target='s2')
            if not cycle:
                with self.assertRaises(PermissionError):
                    pipe.project(up, SAMPLE, after=parent, **VISION)
                continue
            child = pipe.project(up, SAMPLE, after=parent, **VISION)
            with self.assertRaises(BudgetExceeded):
                pipe.project(down, SAMPLE, **VISION)
            a.revoke(next(iter(first)))
            with self.assertRaises(PermissionError):
                pipe.deliver(child, target='s1')
