"""Simulation and agent exchanges on disposable native stories only."""

from copy import deepcopy
from itertools import count
import unittest

from building_protocol import PreviewRequired
from native_simulation import initialize, settle
from native_story import Story
from state import initial


def wait(minutes=0, **edits):
    return dict(input='等待', narration='等完了。', minutes=minutes, **edits)


def event(key, *specs, **fields):
    return dict(event_id=key, event_type='note', projections_spec=list(specs)) | fields


def candidate(key, minute=1, **options):
    return dict(type='director_candidate', candidate_id=key, subgraph_root_id='scene:cafe',
                next_eval_minute=minute) | options


def task(key, minute, **options):
    return dict(task_id=key, due_time=minute, event=event(key)) | options


def sale(room):
    return event('sale', event_type='menu_update', location_id='scene:' + room, facts={'menu': {'茶': 5}})


class SimulationTests(unittest.TestCase):
    def start(self, story='old-town'):
        self.world = Story()
        self.addCleanup(self.world.close)
        self.world.start(story_id=story, seed=5)
        self.serial = count()

    def head(self, branch='main'):
        return self.world.info()['branches'][branch]['head']

    def private(self, branch='main'):
        return self.world._call('read', node=self.head(branch), section='private')

    def play(self, draft, *, preview=False, branch='main'):
        info = self.world.info()
        receipt = self.world.play(draft, branch=branch, expected=info['branches'][branch],
                                  request_id=f'turn-{next(self.serial)}', preview=preview)
        if preview:
            self.assertEqual(self.world.info(), info)
        return receipt['result']

    def test_schedule_interrupt_and_fork(self):
        self.start()
        self.play(wait(1))
        self.assertNotIn('$simulation', self.private())
        schedule = [task('call', 3, requires_player_decision=True, reason='电话响了。'),
                    task('offer', 3, event=sale('cafe')), task('later', 4)]
        self.play(wait(simulation={'schedule': schedule}))
        base = self.head()
        self.world.fork('other', base)
        before = self.private()
        self.assertTrue(before['$simulation'])
        draft = wait(10, changes={'memory': {'next': '未来'}}, simulation={'events': [event('future')]})
        preview = self.play(draft, preview=True)['simulation']
        self.assertEqual(self.private(), before)
        self.assertEqual(preview['status'], 'interrupted')
        self.assertEqual(preview['executed'], ['call', 'offer'])
        self.assertEqual((preview['actual_end_time'], preview['target_time']), (3, 11))
        receipt = self.play(draft)
        self.assertEqual(receipt['simulation'], preview)
        self.assertIn('interrupted 3 电话响了。', receipt['rendered'])
        self.assertNotIn('等完了。', receipt['rendered'])
        after = self.world.read(self.head())
        self.assertEqual(after['turn']['narration'], '电话响了。')
        self.assertEqual(after['scenes']['cafe']['menu']['茶'], 5)
        self.assertNotEqual(after['memory']['next'], '未来')
        records = self.private()
        self.assertNotIn('causal/events/future', records)
        self.assertNotIn('scheduled/call', records)
        self.assertIn('scheduled/later', records)
        self.assertEqual(self.play(wait(1))['simulation']['executed'], ['later'])
        self.assertEqual(self.private('other'), before)
        self.play(draft, branch='other')
        other = self.head('other')
        self.assertGreater(other, base + 1)
        self.assertEqual(self.private('other')['causal/events/call']['recorded_at'], other)

    def test_director_tasks_bound_to_version_and_input(self):
        self.start()
        self.play(wait(simulation={
            'field_types': {'pressure': {'type': 'Integer', 'merge': 'override'}},
            'fields': [dict(field_id='p', key='pressure', scope_node_id='world', value=3)],
            'events': [event('start', candidate('news'))]}))
        probe = dict(input='等待', minutes=5)
        version = self.world.version('main')
        pending = self.play(probe, preview=True)['simulation']['director']
        self.assertEqual(self.world.version('main'), version)
        self.assertEqual(self.play(wait(5), preview=True)['simulation']['director'], pending)
        job, = pending['requests']
        self.assertEqual(job['context']['fields'], {'pressure': 3})
        self.assertNotIn('director_budget/0', self.private())
        reply = {job['task_id']: {'events': [event('report')]}}
        draft = wait(5, simulation={'director_replies': reply})
        with self.assertRaisesRegex(ValueError, '导演答复'):
            self.play(dict(draft, input='改了'))
        self.assertEqual(self.play(draft, preview=True)['simulation']['director']['accepted'], ['news'])
        deferred = self.play(wait(5))
        self.assertEqual(deferred['simulation']['director']['deferred'], ['news'])
        self.assertIn('【导演结算】', deferred['rendered'])
        self.assertNotIn('director_budget/0', self.private())
        self.world.undo('main', self.world.info()['branches']['main'])
        self.assertNotEqual(self.world.version('main'), version)
        with self.assertRaisesRegex(ValueError, '导演答复'):
            self.play(draft)
        fresh, = self.play(probe, preview=True)['simulation']['director']['requests']
        accepted = wait(5, simulation={'director_replies': {fresh['task_id']: reply[job['task_id']]}})
        self.assertEqual(self.play(accepted)['simulation']['director']['accepted'], ['news'])
        self.assertEqual(self.private()['causal/events/report']['valid_time'], 1)
        self.assertEqual(self.private()['director_budget/0'], 1)

    def test_watch_and_rejected_proposal_do_not_publish_partial_events(self):
        self.start()
        risk = dict(type='std.Percentage', label='风险', audience='hidden', importance='normal')
        node = dict(type='graph.Shop', properties={'risk': 0})
        self.play(wait(graph={'node_types': {'graph.Shop': {'fields': {'risk': risk}}}, 'nodes': {'shop': node}}))
        watch = candidate('shop', 200, watch_field='risk', subgraph_root_id='node:shop')
        self.play(wait(simulation={'events': [event('watch', watch, candidate('skip', 2))]}))
        self.play(wait(1, graph={'nodes': {'shop': dict(node, properties={'risk': 95})}}))
        jobs = self.play(wait(2), preview=True)['simulation']['director']['requests']
        self.assertEqual(jobs[0]['candidate']['total_score'], 0.95)
        bad = [event('partial'), event('forbidden', actor_ids=[jobs[0]['controlled_id']])]
        replies = {jobs[0]['task_id']: {'events': bad}, jobs[1]['task_id']: None}
        report = self.play(wait(2, simulation={'director_replies': replies}))['simulation']['director']
        self.assertEqual((report['discarded'], report['skipped']), (['shop'], ['skip']))
        self.assertNotIn('causal/events/partial', self.private())
        self.assertEqual(self.private()['director/shop']['cooldown_until'], 1441)

    def test_building_review_before_publication(self):
        self.start('kitchen')
        action = dict(id='brew', type='building.Prepare', roles={'actor': 'character:player',
                      'ingredient': 'item:grounds'}, params=dict(detail='brewer', item='brewer',
                      recipe='brew', product='coffee_1'))
        draft = wait(1, actions=[action], simulation={'events': [event('kitchen')]})
        before = self.world.info()
        request, = self.play(draft, preview=True)['simulation']['building']['requests']
        with self.assertRaises(PreviewRequired):
            self.play(draft)
        raw = dict(protocol='building/1', draft=draft, replies={request['task_id']: request['reply']})
        ticket = self.play(raw, preview=True)['simulation']['building']['ticket']
        with self.assertRaises(PreviewRequired):
            self.play(dict(raw, draft=dict(draft, narration='改稿'), ticket=ticket))
        self.assertEqual(self.world.info(), before)
        self.assertNotIn('causal/events/kitchen', self.private())
        self.play(dict(raw, ticket=ticket))
        after = self.world.read(self.head())
        self.assertIn('coffee_1', after['items'])
        self.assertEqual(after['components']['item:grounds']['reality.Material']['portions'], 1)
        self.assertIn('causal/events/kitchen', self.private())

    def test_independent_pulses_and_native_breakpoint(self):
        self.start('chime')
        self.play(wait(simulation={'schedule': [task('tea', 2, event=sale('room')), task('later', 3)]}))

        def pulse(kind, ticks=0, who='sleeper', **params):
            advance = dict(clock='chime.Dream', ticks=ticks) if ticks else dict(event_only=True)
            action = dict(id='a', type='chime.' + kind, roles={'actor': 'node:' + who}, params=params)
            return self.play(dict(input='试试', narration='钟声。', advance=advance, actions=[action]))

        report = pulse('Sleep', who='body')['simulation']
        self.assertEqual(report['evolution_report'], {'switch': True})
        self.assertNotIn('actual_end_time', report)
        with self.assertRaises(ValueError):
            self.play(wait(3))
        pulse('Walk', 5, to='node:tower')
        pulse('Ring', 1)
        pulse('Wake')
        self.assertIn('scheduled/tea', self.private())
        self.assertEqual(self.world.read(self.head(), 'world', 'elapsed_minutes'), 0)
        report = self.play(wait(10))['simulation']
        self.assertEqual(report['actual_end_time'], 2)
        self.assertTrue(report['evolution_report']['interrupted'])
        self.assertNotIn('events', report['evolution_report'])
        self.assertEqual(self.world.read(self.head(), 'scenes', 'room', 'menu'), {'茶': 5})
        self.assertIn('scheduled/later', self.private())

    def test_causal_projection_uses_receipt_and_actual_node(self):
        facts = initial(seed=3)
        facts['rewrites']['projections']['economy.Paid'] = {
            'causal': {'actors': ['actor'], 'targets': ['recipient'],
                       'constraints': [dict(target='recipient', predicate='exists', value=True)]}}
        records = initialize(facts)
        self.assertEqual(records, {'$simulation': True})
        draft = wait(10, payments=[{'from': 'tursom', 'to': 'anna', 'amount': 5, 'reason': 'private'}])
        old = deepcopy(facts)
        args = dict(head=3, next_id=19, version='v')
        _, preview, _ = settle(facts, records, draft, preview=True, **args)
        graph, edits, _ = settle(facts, records, draft, preview=False, **args)
        self.assertEqual(edits, preview)
        self.assertEqual(facts, old)
        self.assertEqual(records, {'$simulation': True})
        paid, = [v for k, v in edits.items() if k.startswith('causal/events/outcome:')]
        self.assertEqual(paid['recorded_at'], 19)
        self.assertEqual(paid['facts'], {'outcome_id': graph._facts['turn']['outcomes'][0]['id']})
        self.assertEqual(graph._facts['characters']['tursom']['cash'], old['characters']['tursom']['cash'] - 5)
        conflict = dict(type='constraint', target_id='character:anna', kind='HARD', granularity='point',
                        predicate='exists', op='eq', value=False)
        bad = dict(draft, simulation={'events': [event('prior', conflict)]})
        for preview in (True, False):
            with self.assertRaises(ValueError):
                settle(facts, records, bad, preview=preview, **args)
        self.assertEqual(facts, old)
        self.assertEqual(records, {'$simulation': True})


if __name__ == '__main__':
    unittest.main()
