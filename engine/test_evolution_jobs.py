"""Standalone contract tests. No story, save, service or third-party imports."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

if __package__:
    from .domains import evolution_jobs as jobs
else:
    from domains import evolution_jobs as jobs


D, R = 'demo.Dream', 'demo.Real'
SCOPE = dict(layer='demo.Sleep', clock=D)
TOOL, LOT = 'demo.Tool', 'demo.Apple'


def world(spec=None):
    rt = dict(seed=123, times={D: 0, R: 100}, active='sleeper', facets={
        'sleeper': dict(actor='character:traveler', layer='demo.Sleep'),
        'rival': dict(actor='character:rival', layer='demo.Sleep', generation=3),
        'body': dict(actor='character:traveler', layer='demo.Body')})
    if spec is not None:
        jobs.initialize(rt, spec)
    return rt


def tick(rt, until, clock=D):
    rt['times'][clock] = until
    return jobs.advance(rt, clock, until)


def action(op, key, actor='sleeper', **params):
    return dict(id=key, type='demo.' + op, roles={'actor': 'node:' + actor}, params=params)


def play(rt, *requests):
    return jobs.act(rt, D, rt['times'][D], list(requests))


def scheduled(at, op, key, actor='sleeper', **params):
    return dict(at=at, type='demo.' + op, id=key, actor=actor, params=params)


def lot(policy, stock=1, amount=1, **opts):
    return dict(resources={LOT: dict(SCOPE, kind='stock', policy=policy, stock=stock, **opts)},
                actions={'demo.Take': dict(op='claim', resource=LOT, amount=amount, emit='demo.Taken')},
                schedule=[scheduled(1, 'Take', 'take', who) for who in ('sleeper', 'rival')])


def repair(*schedule, release=True, refund=True, timeout=None, materials=50):
    tool = dict(SCOPE, kind='tool', materials=materials, policy='deny_all')
    if timeout:
        tool.update(policy='queue', timeout=timeout, cancel=True, release='on_free')
    defs = {'demo.' + op.title(): dict(op=op, resource=TOOL) for op in ('pause', 'resume', 'cancel')}
    defs['demo.Fix'] = dict(op='start', resource=TOOL, duration=10, cost=1, emit='demo.Repaired',
                            release_on_pause=release, refund_unused=refund)
    return dict(resources={TOOL: tool}, actions=defs, schedule=list(schedule))


def tool(rt):
    return rt['jobs']['resources'][TOOL]


class JobsTest(unittest.TestCase):
    def test_empty_plan_monotone_and_no_writes_elsewhere(self):
        rt = world({})
        before = deepcopy(rt)
        self.assertEqual(tick(rt, 10**6), [])
        self.assertEqual(tick(rt, 10**6), [])
        before['times'][D] = before['jobs']['last'][D] = 10**6
        self.assertEqual(rt, before)
        with self.assertRaises(ValueError):
            tick(rt, 0)
        with self.assertRaises(ValueError):
            jobs.initialize(rt, {})

    def test_priority_and_explicit_ties(self):
        for scores, tie, expected in [({'sleeper': 1}, 'id', {'sleeper': 1}),
                                      ({}, 'id', {'rival': 1}), ({}, 'deny_all', {})]:
            rt = world(lot('priority', scores=scores, tie=tie))
            events = tick(rt, 2)
            resource = rt['jobs']['resources'][LOT]
            self.assertEqual(resource['holdings'], expected)
            self.assertEqual(resource['stock'], 1 - len(expected))
            self.assertEqual([e['source'] for e in events if e['type'] == 'demo.Taken'], list(expected))
            self.assertEqual([e['at'] for e in events], [1, 1])
            self.assertEqual(tick(rt, 3), [])

    def test_lottery_one_draw_per_group_replay_and_reload(self):
        for spec in (lot('lottery'), lot('priority', scores={}, tie='lottery')):
            a = world(spec)
            spec['schedule'].reverse()
            b = json.loads(json.dumps(world(spec), sort_keys=True))
            with patch.object(jobs, 'draw', wraps=jobs.draw) as draw:
                events = tick(a, 10)
                draw.assert_called_once()
            self.assertEqual(events, tick(b, 1) + tick(b, 10))
            self.assertEqual(a, b)
            self.assertCountEqual([e['status'] for e in events], ['granted', 'denied'])
            winner, = [e for e in events if 'draw' in e]
            self.assertEqual(events[winner['draw']['result']], winner)
            self.assertNotIn('seed', json.dumps(winner))

    def test_deny_all_and_serial_actions_are_distinct(self):
        spec = lot('deny_all')
        self.assertEqual([e['status'] for e in tick(world(spec), 1)], ['denied', 'denied'])
        spec['schedule'] = []
        rt = world(spec)
        first = action('Take', 'one')
        self.assertEqual([e['type'] for e in play(rt, first, action('Take', 'two'))],
                         ['demo.Taken', 'jobs.Denied'])
        self.assertEqual(play(rt, first), [])
        self.assertEqual(rt['jobs']['resources'][LOT]['holdings'], {'sleeper': 1})

    def test_largest_remainder_and_no_overdraft(self):
        for stock, amounts, expected in [(5, (5, 5), [3, 2]), (5, (2, 4), [2, 3]),
                                         (8, (2, 4), [2, 4]), (0, (2, 4), [0, 0])]:
            spec = lot('proportional', stock, amounts[1], tie='id')
            spec['actions']['demo.Other'] = dict(op='claim', resource=LOT, amount=amounts[0])
            spec['schedule'][1]['type'] = 'demo.Other'
            rt = world(spec)
            events = tick(rt, 1)
            spec['schedule'].reverse()
            self.assertEqual(events, tick(world(spec), 1))
            self.assertEqual([e.get('amount', 0) for e in events], expected)
            self.assertEqual(rt['jobs']['resources'][LOT]['stock'], stock - sum(expected))
            if amounts == (5, 5):
                self.assertEqual([e['status'] for e in events], ['partial', 'partial'])

    def test_queue_registration_release_expiry_and_cancel(self):
        rt = world(repair(timeout=15))
        results = play(rt, *(action('Fix', key) for key in ('first', 'z', 'a', 'b')))
        self.assertEqual([e['status'] for e in results], ['granted', 'queued', 'queued', 'queued'])
        self.assertEqual(play(rt, action('Cancel', 'stop', job='a'))[0]['status'], 'cancelled')
        self.assertEqual(tick(rt, 9), [])
        events = tick(rt, 1000000)
        self.assertEqual([(e['at'], e['status'], e['action']) for e in events], [
            (10, 'completed', 'first'), (10, 'granted', 'z'), (15, 'denied', 'b'), (20, 'completed', 'z')])
        self.assertEqual(events[2]['reason'], 'timeout')
        self.assertEqual(tool(rt)['materials'], 30)
        self.assertEqual(tool(rt)['queue'], [])

    def test_queue_same_tick_revocation_and_timeout_before_acquisition(self):
        rt = world(repair(scheduled(2, 'Fix', 'n', 'rival'), scheduled(2, 'Fix', 'mine'), timeout=10))
        events = tick(rt, 12)
        self.assertEqual([e['source'] for e in events], ['rival', 'sleeper', 'rival', 'sleeper'])
        self.assertEqual(events[-1]['reason'], 'timeout')
        self.assertIsNone(tool(rt)['holder'])

    def test_addressed_draw_vector_and_coordinates(self):
        key = [123, 'demo.Sleep', 'demo.Die', [['actor', 'node:sleeper', 1]], 7, 'sleeper:roll', 'roll', 0]
        expected = dict(algorithm='jobs.sha256/1', result=6,
                        digest='3c43bb01044c7819ece553735550019f3fe55584c10a2f7ff951b62b7421ae7d')
        self.assertEqual(jobs.draw(*key, 1, 6), expected)
        for i, x in enumerate([124, 'demo.Body', 'demo.Test', [['actor', 'node:sleeper', 2]],
                               None, 'sleeper:roll2', 'roll2', 1]):
            changed = key.copy()
            changed[i] = x
            receipt = jobs.draw(*changed, -3, -3)
            self.assertNotEqual(receipt['digest'], expected['digest'])
            self.assertEqual(receipt['result'], -3)

    def test_random_isolation_and_per_intent_dedup(self):
        spec = dict(actions={'demo.Die': dict(SCOPE, op='roll', low=1, high=6, facet='sleeper'),
                             'demo.RealDie': dict(op='roll', layer='demo.Body', clock=R, low=0, high=5)})
        a, b = world(spec), world(spec)
        tick(a, 7)
        roll = action('Die', 'roll')
        one, two = play(a, roll, action('Die', 'second'))
        self.assertNotEqual(one['draw']['digest'], two['draw']['digest'])
        self.assertEqual(play(a, roll), [])
        for rt in (a, b):
            rt['active'] = 'body'
        def real(rt):
            return jobs.act(rt, R, 100, [action('RealDie', 'roll', 'body')])
        self.assertEqual(real(a), real(b))
        self.assertEqual(tick(b, 7), [])
        b['active'] = 'sleeper'
        self.assertEqual(play(b, roll), [one])

    def test_clockless_draw_rejects_biased_tail_without_changing_address(self):
        rt = world()
        rt.update(times={}, layers={'demo.Sleep': {}})
        spec = {'actions': {'demo.Die': dict(op='roll', layer='demo.Sleep', low=1, high=6)}}
        jobs.initialize(rt, spec)
        actual = []
        sha = jobs.sha256

        def controlled(data):
            actual.append(data)
            if len(actual) <= 2:
                value = b'\xff' * 32 if len(actual) == 1 else bytes(32)
                return unittest.mock.Mock(digest=lambda: value)
            return sha(data)

        with patch.object(jobs, 'sha256', controlled):
            event, = jobs.act(rt, None, 0, [action('Die', 'roll')])
        self.assertEqual(event['draw']['result'], 1)
        self.assertEqual(event['draw']['digest'], sha(actual[2]).hexdigest())
        self.assertEqual(actual[0], actual[2] + jobs._encode(0))
        self.assertEqual(actual[1], actual[2] + jobs._encode(1))
        self.assertEqual(rt['jobs']['last'], {})
        with self.assertRaises(ValueError):
            jobs.advance(rt, None, 0)
        with self.assertRaises(ValueError):
            jobs.initialize(world(), dict(spec, schedule=[scheduled(1, 'Die', 'die')]))

    def test_scheduled_pause_resume_split_and_single_product(self):
        base = world(repair(scheduled(4, 'Pause', 'blackout', job='work')))
        play(base, action('Fix', 'work'))
        self.assertEqual(tool(base)['activities']['sleeper:work']['progress'], 0)
        def run(rt, step):
            events = []
            for t in (range(1, 25) if step else [24]):
                events.extend(tick(rt, t))
            a = tool(rt)['activities']['sleeper:work']
            self.assertEqual((a['progress'], a['paid'], a['reserved'], a['due']), (4, 4, 6, None))
            rt = json.loads(json.dumps(rt))
            events.extend(play(rt, action('Resume', 'again', job='work')))
            self.assertEqual(tool(rt)['activities']['sleeper:work']['due'], 30)
            for t in (range(25, 51) if step else [50]):
                events.extend(tick(rt, t))
            return events, rt
        events, rt = run(deepcopy(base), False)
        self.assertEqual((events, rt), run(base, True))
        self.assertEqual([(e['at'], e['type']) for e in events],
                         [(4, 'jobs.Paused'), (24, 'jobs.Resumed'), (30, 'demo.Repaired')])
        self.assertEqual((events[-1]['paid'], tool(rt)['materials']), (10, 40))
        self.assertEqual(tool(rt)['activities'], {})
        self.assertEqual(play(rt, action('Fix', 'work')), [])

    def test_cancel_beats_pause_beats_completion(self):
        pause = scheduled(10, 'Pause', 'a', job='work')
        cancel = scheduled(10, 'Cancel', 'z', job='work')
        rt = world(repair(pause, cancel))
        play(rt, action('Fix', 'work'))
        e, = tick(rt, 20)
        self.assertEqual((e['status'], e['paid'], e['refunded']), ('cancelled', 10, 0))
        self.assertEqual(tool(rt)['activities'], {})
        rt = world(repair(pause))
        play(rt, action('Fix', 'work'))
        self.assertEqual([e['status'] for e in tick(rt, 20)], ['paused'])
        self.assertEqual([e['status'] for e in play(rt, action('Resume', 'go', job='work'))],
                         ['resumed', 'completed'])
        self.assertEqual(tick(rt, 30), [])

    def test_cancel_paused_work_never_releases_new_holder(self):
        for refund in (True, False):
            rt = world(repair(refund=refund, timeout=20))
            play(rt, action('Fix', 'one'), action('Fix', 'two'))
            tick(rt, 4)
            events = play(rt, action('Pause', 'rest', job='one'), action('Resume', 'try', job='one'))
            self.assertEqual([e['status'] for e in events], ['paused', 'granted', 'denied'])
            cancel = action('Cancel', 'stop', job='one')
            self.assertEqual(play(rt, cancel, cancel)[0]['refunded'], 6 if refund else 0)
            self.assertEqual(tick(rt, 10), [])
            self.assertEqual(tool(rt)['holder'], 'sleeper:two')
            self.assertEqual(tick(rt, 14)[0]['action'], 'two')
            self.assertEqual(tool(rt)['materials'], 36 if refund else 30)

    def test_hold_during_pause_generation_and_insufficient_cost(self):
        rt = world(repair(release=False))
        play(rt, action('Fix', 'a'), action('Pause', 'p', job='a'))
        self.assertEqual(play(rt, action('Fix', 'b'))[0]['status'], 'denied')
        self.assertEqual(tool(rt)['holder'], 'sleeper:a')
        for obj in (tool(rt), rt['facets']['sleeper']):
            obj['generation'] = 2
            with self.assertRaisesRegex(ValueError, 'stale'):
                play(deepcopy(rt), action('Resume', 'r', job='a'))
            obj['generation'] = 1
        rt = world(repair(materials=9))
        self.assertEqual(play(rt, action('Fix', 'a'))[0]['reason'], 'materials')
        self.assertIsNone(tool(rt)['holder'])

    def test_fail_closed_and_discard_working_copy(self):
        spec = repair(scheduled(1, 'Auto', 'n', 'rival'))
        spec['actions']['demo.Auto'] = dict(spec['actions']['demo.Fix'], automatic=True)
        spec['actions']['demo.Rival'] = dict(spec['actions']['demo.Fix'], facet='rival')
        rt = world(spec)
        spec['actions']['demo.Auto']['duration'] = 1000
        self.assertEqual(tick(rt, 1)[0]['source'], 'rival')
        before = deepcopy(rt)
        for bad in (action('Fix', 'bad', 'rival'), action('Fix', 'bad', 'body'), action('Auto', 'bad'),
                    action('Rival', 'bad'), action('Fix', 'bad', cost=0), action('Cancel', 'bad', job='n'),
                    action('Cancel', 'first', job='n'), dict(action('Fix', 'bad'), emit='demo.Win')):
            with self.assertRaises(ValueError):
                play(deepcopy(rt), action('Fix', 'first'), bad)
        self.assertEqual(rt, before)
        with self.assertRaises(ValueError):
            jobs.act(rt, R, 100, [action('Fix', 'start')])
        self.assertEqual(tick(rt, 1000, R), [])
        self.assertEqual(tick(rt, 11)[0]['type'], 'demo.Repaired')

    def test_static_rejections_and_checked_deadline(self):
        incomplete = repair(timeout=3)
        del incomplete['actions']['demo.Cancel']
        for spec in (incomplete, lot('priority', scores={}), lot('priority', scores={'body': 1}, tie='id'),
                     lot('unknown'), lot('lottery', True), lot('proportional', tie='lottery'),
                     repair(scheduled(0, 'Fix', 'bad')), repair(scheduled(2, 'Resume', 'bad', job='a')),
                     repair(scheduled(1, 'Fix', 'bad', 'body')), {'actions': {'bad': {}}},
                     {'resources': {'demo.Tool': dict(SCOPE, kind='tool', policy='proportional', tie='id')}},
                     {'actions': {'demo.X': dict(SCOPE, op='roll', low=1, high=2.0)}}, {'unknown': 1}):
            rt = world()
            with self.assertRaises(ValueError, msg=spec):
                jobs.initialize(rt, spec)
            self.assertNotIn('jobs', rt)
        rt = world(repair())
        tick(rt, jobs.LIMIT)
        with self.assertRaises(ValueError):
            play(deepcopy(rt), action('Fix', 'work'))


if __name__ == '__main__':
    unittest.main()
