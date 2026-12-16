"""Native jobs contracts at the Python host boundary; no story or storage."""
import json
import unittest
from copy import deepcopy

if __package__:
    from . import test_evolution_jobs as case
else:
    import test_evolution_jobs as case

jobs = case.jobs


class NativeJobsTest(unittest.TestCase):
    def test_one_lottery_receipt_per_group_and_replay(self):
        for spec in (case.lot('lottery'), case.lot('priority', scores={}, tie='lottery')):
            a = case.world(spec)
            spec['schedule'].reverse()
            b = json.loads(json.dumps(case.world(spec), sort_keys=True))
            events = case.tick(a, 10)
            self.assertEqual(events, case.tick(b, 1) + case.tick(b, 10))
            self.assertEqual(a, b)
            winner, = [e for e in events if 'draw' in e]
            self.assertEqual(winner['draw'], dict(algorithm='jobs.sha256/1', result=1,
                digest='6cb483987ab6d196abb6daff66c6b4db934de1e159076c6160c8618de6bec9cd'))
            self.assertEqual(events[winner['draw']['result']], winner)
            self.assertNotIn('seed', json.dumps(winner))

    def test_clockless_address_and_retry(self):
        rt = case.world()
        rt.update(times={}, layers={'demo.Sleep': {}})
        jobs.initialize(rt, {'actions': {'demo.Die': dict(op='roll', layer='demo.Sleep', low=1, high=6)}})
        req = case.action('Die', 'roll')
        event, = jobs.act(rt, None, 0, [req, req])
        self.assertEqual(event['draw'], dict(algorithm='jobs.sha256/1', result=1,
            digest='f3bb4cf966784d6e144f4ffdab79c5492c49eef7d9e02dacc1d7db7a74daeca4'))
        self.assertEqual(rt['jobs']['last'], {})
        with self.assertRaisesRegex(ValueError, 'jobs: clock mismatch'):
            jobs.advance(rt, None, 0)

    def test_large_seed_and_full_width(self):
        for seed, expected in [(2**256 - 1, 3095676075169847), (1 - 2**256, 8189494798719010)]:
            receipt = jobs.draw(seed, '世界', 'demo.Die', [('actor', 'node:某某', 2)], None,
                                '触发', '\U0001f3b2', 42, -jobs.LIMIT, jobs.LIMIT)
            self.assertEqual(receipt['result'], expected)
        rt = case.world(case.lot('proportional', jobs.LIMIT, jobs.LIMIT, tie='id'))
        self.assertEqual([e['amount'] for e in case.tick(rt, 1)], [2**52, 2**52 - 1])

    def test_promoted_waiter_preserves_schedule_and_registration(self):
        rt = case.world(case.repair(case.scheduled(2, 'Fix', 'next', 'rival'), timeout=20))
        case.play(rt, case.action('Fix', 'first'))
        case.tick(rt, 2)
        waiting, = case.tool(rt)['queue']
        case.tick(rt, 11)
        rt = json.loads(json.dumps(rt))
        active = case.tool(rt)['activities']['rival:next']
        self.assertEqual({k: active[k] for k in waiting}, waiting)
        self.assertEqual((active['progress'], active['due']), (1, 20))

    def test_failed_batch_does_not_publish(self):
        rt = case.world(case.repair())
        before = deepcopy(rt)
        with self.assertRaisesRegex(ValueError, '^jobs: unknown or foreign activity$'):
            case.play(rt, case.action('Fix', 'start'), case.action('Pause', 'stop', job='other'))
        self.assertEqual(before, rt)

    def test_locked_declaration_order_survives_advance(self):
        spec = case.lot('priority', scores={'sleeper': 1, 'rival': 0}, tie='id')
        spec['schedule'][0]['at'] = 20
        rt = case.world(spec)
        resource = rt['jobs']['resources'][case.LOT]
        fields = list(resource)
        pending = json.dumps(rt['jobs']['schedule'][1:])
        case.tick(rt, 1)
        after = rt['jobs']['resources'][case.LOT]
        self.assertEqual(list(after), fields)
        self.assertEqual(list(after['scores']), ['sleeper', 'rival'])
        self.assertEqual(json.dumps(rt['jobs']['schedule']), pending)
