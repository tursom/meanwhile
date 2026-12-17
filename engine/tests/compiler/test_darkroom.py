"""R1: run the darkroom through the same conversation and activity boundaries as the study."""

from runtime import tasks
from test_native_facts import say
from test_recall_pages import turn
from tests.fixtures.darkroom import Darkroom
from .test_cognition_scheduler import ConversationCase


class DarkroomTest(ConversationCase):
    activity_domain = Darkroom()

    def configure(self, facts):
        facts['world']['location'] = facts['scenes']['street']['name'] = '暗室'
        facts['components']['character:bob']['play.SensoryDeprivation'] = dict(
            sight='blocked', sound='open', touch='open', speech='open', mobility='limited',
            state='active', safe_signal='暂停', duration=10)

    def install(self, **options):
        self.scheduler.activities.install(**options)
        self.scheduler.activities.advance(600)

    def start(self, *, amplitude='high', **actors):
        s = self.scheduler
        s.suspend(turn(say('ask', '开始冲洗吗？'), minutes=0), through='ask', responders=tuple(actors))
        window = s.status()['window']['id']
        # Answer in reverse order so reception order cannot decide ownership.
        for who, _, box in reversed(s.dispatch(budget=len(actors))):
            args = dict(kind=actors[who], amplitude=amplitude, time_budget=12)
            attempt = dict(operation='activity.Start', arguments=args)
            s.answer(box.registry.token, dict(graph_patch=dict(operations={}), action_attempts=[attempt]))
        s.resume(window)

    def book(self):
        return self.scheduler.status()['activity']

    def signals(self, who):
        env, _ = self.api.open('main', who)
        codes = self.book()['spec']['signals']
        rows = [r for r in env['payload']['new_perceptions'] if r.get('type') in codes]
        for row in rows:
            self.assertNotIn('source', row)
            self.assertNotIn('amplitude', row)
        return [row['type'] for row in rows]

    def test_tank_competition_charges_once_at_immersion_and_blocks_when_empty(self):
        self.install()
        self.start(anna='develop', bob='develop')
        book = self.book()
        self.assertEqual(list(book['entities']), ['@activity/develop_1'])
        self.assertEqual(book['entities']['@activity/develop_1']['actor'], 'anna')
        self.assertEqual(book['locks']['scene:street/tank'], '@activity/develop_1')
        self.assertNotIn('character:bob/hands', book['locks'])
        self.assertEqual(self.signals('bob'), ['activity.blocked'])
        self.scheduler.activities.advance(601)
        self.assertEqual(self.book()['resources'], dict(developer=1))
        self.scheduler.activities.advance(602)
        self.assertEqual(self.book()['resources'], dict(developer=0))
        self.scheduler.activities.advance(608)
        self.assertFalse(self.book()['locks'])
        self.start(bob='develop')
        self.assertEqual(self.book()['resources'], dict(developer=0))
        self.assertEqual(list(self.book()['entities']), ['@activity/develop_1'])
        self.assertEqual(self.signals('bob'), ['activity.blocked'])

    def test_shared_bench_advances_both_and_releases_only_finished_owner(self):
        self.install()
        self.start(anna='develop', bob='dry')
        develop, dry = '@activity/develop_1', '@activity/dry_2'
        locks = self.book()['locks']
        self.assertEqual(locks['scene:street/bench'], [develop, dry])
        self.assertEqual(locks['character:anna/hands'], develop)
        self.assertEqual(locks['character:bob/hands'], dry)
        self.start(anna='dry')
        self.assertEqual(self.book()['locks'], locks)
        self.assertEqual(self.signals('anna'), ['activity.blocked'])
        self.scheduler.activities.advance(602)
        entities = self.book()['entities']
        for key, stage in [(develop, 'immerse'), (dry, 'hang')]:
            self.assertEqual(entities[key]['completed_checkpoints'], [dict(stage=stage, at=602)])
        self.scheduler.activities.advance(605)
        book = self.book()
        self.assertEqual(book['entities'][dry]['status'], 'completed')
        self.assertEqual(book['entities'][develop]['committed_until'], 605)
        self.assertEqual(book['locks']['scene:street/bench'], [develop])
        self.assertNotIn('character:bob/hands', book['locks'])
        self.scheduler.activities.advance(608)
        self.assertEqual(self.book()['entities'][develop]['status'], 'completed')
        self.assertFalse(self.book()['locks'])

    def test_red_light_masks_film_but_not_same_room_smell(self):
        self.install()
        self.start(anna='develop')
        self.scheduler.activities.advance(608)
        self.assertEqual(self.signals('anna'), ['visual.red_light', 'olfactory.developer', 'activity.completed'])
        self.assertEqual(self.signals('bob'), ['olfactory.developer'])
        self.assertEqual(self.signals('charlie'), [])

    def test_visible_fixed_negative_still_requires_sight(self):
        self.install(red_light=False)
        self.start(anna='develop')
        self.scheduler.activities.advance(608)
        self.assertEqual(self.signals('anna'), ['olfactory.developer', 'visual.negative', 'activity.completed'])
        self.assertEqual(self.signals('bob'), ['olfactory.developer'])
        self.assertEqual(self.signals('charlie'), [])

    def test_overexposure_fails_before_budget_without_fix_or_refund(self):
        self.install(red_light=False)
        self.start(anna='develop', amplitude='low')
        self.scheduler.activities.advance(612)
        book = self.book()
        a = book['entities']['@activity/develop_1']
        self.assertEqual((a['status'], a['committed_until'], a['plan']['deadline']), ('failed', 608, 612))
        self.assertEqual(a['completed_checkpoints'], [dict(stage='immerse', at=602), dict(stage='stop', at=608)])
        self.assertFalse(a['plan']['checkpoints'])
        self.assertFalse(book['locks'])
        self.assertEqual(book['resources'], dict(developer=0))
        self.assertEqual(self.signals('anna'), ['olfactory.developer', 'activity.overexposed', 'activity.failed'])
        self.assertEqual(self.signals('bob'), ['olfactory.developer'])

    def test_adjustment_rescues_exposure_without_replaying_immersion(self):
        self.install()
        self.start(anna='develop', amplitude='low')
        self.scheduler.activities.advance(603)
        before = self.book()['entities']['@activity/develop_1']
        env, box = self.api.open('main', 'anna')
        self.assertIn('develop:active:low', [r['text'] for r in env['payload']['current_state']])
        self.api.submit('main', box.registry.token, dict(operations={}, activity_adjustment=dict(amplitude='high')))
        after = self.book()['entities']['@activity/develop_1']
        self.assertEqual(after['completed_checkpoints'], before['completed_checkpoints'])
        self.assertNotIn('amplitude', before['plan'])
        self.assertEqual(after['plan'], dict(before['plan'], checkpoints=[
            dict(stage='stop', at=606), dict(stage='fix', at=608)]))
        env, _ = self.api.open('main', 'anna')
        self.assertIn('develop:active:high', [r['text'] for r in env['payload']['current_state']])
        self.scheduler.activities.advance(608)
        self.assertEqual(self.book()['entities']['@activity/develop_1']['status'], 'completed')
        self.assertEqual(self.book()['resources'], dict(developer=0))
        self.assertEqual(self.signals('anna'), ['activity.completed'])

    def test_adjustment_cannot_backdate_stop(self):
        self.install()
        self.start(anna='develop', amplitude='low')
        self.scheduler.activities.advance(607)
        before = self.book()
        _, box = self.api.open('main', 'anna')
        with self.assertRaises(tasks.BadProposal):
            self.api.submit('main', box.registry.token, dict(operations={}, activity_adjustment=dict(amplitude='high')))
        self.assertEqual(self.book(), before)

    def test_light_leak_wins_tie_before_immersion(self):
        self.install(events=[dict(kind='light_leak', at=602)])
        self.start(anna='develop')
        self.scheduler.activities.advance(608)
        book = self.book()
        a = book['entities']['@activity/develop_1']
        self.assertEqual((a['status'], a['committed_until']), ('interrupted', 602))
        self.assertFalse(a['completed_checkpoints'])
        self.assertFalse(a['plan']['checkpoints'])
        self.assertFalse(book['locks'])
        self.assertEqual(book['resources'], dict(developer=1))
        self.assertEqual(self.signals('anna'), ['visual.light_leak', 'activity.interrupted'])

    def test_light_leak_after_immersion_neither_refunds_nor_stops_drying(self):
        self.install(events=[dict(kind='light_leak', at=603)])
        self.start(anna='develop', bob='dry')
        self.scheduler.activities.advance(603)
        book = self.book()
        a = book['entities']['@activity/develop_1']
        self.assertEqual((a['status'], a['committed_until']), ('interrupted', 603))
        self.assertEqual(a['completed_checkpoints'], [dict(stage='immerse', at=602)])
        self.assertFalse(a['plan']['checkpoints'])
        self.assertEqual(book['locks'], {'character:bob/hands': '@activity/dry_2',
                                        'scene:street/bench': ['@activity/dry_2']})
        self.scheduler.activities.advance(608)
        self.assertEqual(self.book()['resources'], dict(developer=0))
        self.assertEqual(self.book()['entities']['@activity/dry_2']['status'], 'completed')
        self.assertFalse(self.book()['locks'])
