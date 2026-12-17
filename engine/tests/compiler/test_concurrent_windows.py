"""R2: two disjoint causal prefixes on one real story branch."""

from runtime import tasks
from runtime.cognition_scheduler import CognitionScheduler
from runtime.coordination import windows
from runtime.subjective_patch import root
from test_native_facts import say
from test_recall_pages import turn
from tests.fixtures.darkroom import Darkroom
from .test_activities import proposal
from .test_cognition_scheduler import ConversationCase, reply
from .test_phenomenal import normalize


class RemoteLab(Darkroom):
    def configure(self, state, **options):
        cfg, events, resources = super().configure(state, **options)
        cfg['room'] = 'bedroom'
        return cfg, events, resources

    def schema(self, config):
        spec = super().schema(config)
        spec['id'] = 'remote/1'
        for claims in spec['claims'].values():
            for claim in claims:
                claim['key'] = claim['key'].replace('scene:street/', 'scene:bedroom/')
        spec['claims']['travel'] = [dict(key='character:$actor/locomotion', capability='spatial.Located', mode='exclusive')]
        return spec

    def validate(self, args):
        if args['kind'] != 'travel':
            super().validate(args)

    def plan(self, frame, who, args):
        if args['kind'] == 'travel':
            return dict(checkpoints=[dict(stage='hall', at=frame.at + 2), dict(stage='door', at=frame.at + 4)])
        return super().plan(frame, who, args)

    def checkpoint(self, frame, activity, stage):
        who = activity['actor']
        if stage == 'hall':
            frame.action('spatial.Move', who, dict(route=['living_room', 'entrance']))
        elif stage == 'door':
            frame.action('spatial.SetDoor', who, dict(passage='front', door='open'))
            frame.action('spatial.Move', who, dict(route=['street']))
        else:
            super().checkpoint(frame, activity, stage)
            if stage == 'immerse':
                frame.emit('visual.light_leak', frame.config['room'])
                frame.pause(activity, 'emergency')


class MultiWindow(ConversationCase):
    activity_domain = RemoteLab()

    def configure(self, facts):
        for who in ('charlie', 'bob'):
            facts['characters'][who]['spatial']['scene'] = 'bedroom'
        facts['components']['character:charlie'].pop('play.SensoryDeprivation')

    def begin(self, branch='main'):
        s = CognitionScheduler(self.api, branch)
        s.activities.install()
        s.activities.advance(600)
        s.suspend(turn(say('trust', '相信我吗？'), minutes=0), through='trust', responders=['anna'])
        key = s.status()['window']['id']
        (_, _, box), = s.dispatch(budget=1, window_id=key)
        return s, key, box

    def remote(self, s):
        line = dict(say('remote', '准备好了吗？'), roles=dict(actor='character:bob', room='scene:bedroom'))
        s.suspend(turn(line, minutes=0), through='remote', responders=['charlie'])
        key, = s.status()['parallel']
        (_, _, box), = s.dispatch(budget=1, window_id=key)
        return key, box

    def start(self, s, kind):
        key, box = self.remote(s)
        s.answer(box.registry.token, proposal('activity.Start', kind=kind, time_budget=12, amplitude='high'))
        s.resume(key)

    def facts(self):
        return self.db.read(self.db.info()['branches']['main']['head'])

    def test_remote_checkpoint_and_judgment(self):
        s, main, original = self.begin()
        self.start(s, 'develop')
        s.advance(610)
        record = s.status()
        first, second = windows(record)
        self.assertEqual([first['at'], second['at']], [600, 602])
        self.assertEqual(record['activity']['resources']['developer'], 0)
        self.assertEqual(record['activity']['entities']['@activity/develop_1']['status'], 'paused')
        self.assertEqual(self.facts()['world']['elapsed_minutes'], 600)
        self.assertEqual(s.dispatch(window_id=second['id'], budget=0), [])
        (_, env, session), = s.dispatch(window_id=second['id'], budget=1)
        self.assertIn('visual.light_leak', str(env['payload']))
        self.assertNotIn('相信我吗', str(env['payload']))
        self.assertNotIn('light_leak', str(original.query_recall({'cue': '信的下落'})))
        s.answer(session.registry.token, proposal('activity.Decide', choice='continue'))
        s.resume(second['id'])
        s.activities.advance(608)
        self.assertEqual(s.status()['activity']['entities']['@activity/develop_1']['status'], 'completed')
        s.answer(original.registry.token, reply())
        result = s.resume(main)
        self.assertEqual(result['outcomes'][0]['at'], 600)
        s.activities.advance(608)
        self.assertEqual(self.facts()['world']['elapsed_minutes'], 608)

    def test_move_parks_before_entry(self):
        s, main, original = self.begin()
        self.start(s, 'travel')
        with self.assertRaises(tasks.BarrierPending):
            s.activities.advance(610)
        record = s.status()
        self.assertEqual(record['activity_at'], 602)
        self.assertEqual(record['parked'][0]['at'], 604)
        self.assertEqual(record['parked'][0]['on'], [main])
        self.assertEqual(self.facts()['characters']['charlie']['spatial']['scene'], 'entrance')
        self.assertEqual(self.facts()['passages']['front']['door'], 'closed')
        before = self.db.info()
        with self.assertRaises(tasks.BarrierPending):
            s.activities.advance(610)
        self.assertEqual(before, self.db.info())
        s.answer(original.registry.token, reply())
        s.resume(main)
        s.resume_waiting()
        self.assertEqual(self.facts()['characters']['charlie']['spatial']['scene'], 'street')
        self.assertFalse(s.status()['parked'])
        self.assertIsNone(s.resume_waiting())

    def test_plain_time_and_ready_subscription_do_not_own_a_barrier(self):
        s = self.scheduler
        s.schedule('anna', minute=600)
        s.advance(600)
        self.assertIn('subscription', [t['cause'] for t in s.opportunities('anna')])
        self.assertIsNone(s.reflect('anna', budget=0))
        self.assertIsNone(s.status()['window'])
        s.suspend(turn(say('ask'), minutes=0), through='ask', responders=['anna'])
        self.assertEqual(s.dispatch(budget=0), [])
        with self.assertRaises(tasks.Blocked):
            s.advance(601)
        self.assertEqual(self.facts()['world']['elapsed_minutes'], 600)

    def test_overlap_rejected_before_publication(self):
        s, main, box = self.begin()
        before = self.db.info()
        with self.assertRaises(tasks.BarrierPending):
            s.suspend(turn(say('again'), minutes=0), through='again', responders=['anna'])
        self.assertEqual(before, self.db.info())
        s.answer(box.registry.token, reply())
        s.resume(main)

    def test_opposite_return_orders_have_equivalent_local_results(self):
        snapshots = []
        for branch, order in [('main', ['anna', 'charlie']), ('other', ['charlie', 'anna'])]:
            s, first, a = self.begin(branch)
            second, c = self.remote(s)
            leases = {'anna': (first, a), 'charlie': (second, c)}
            result = {}
            for who in order:
                key, box = leases[who]
                answer = reply(who)
                receipt = s.answer(box.registry.token, answer)
                result[who] = s.resume(key)['outcomes']
                self.assertEqual(receipt, s.answer(box.registry.token, answer))
            self.assertFalse(list(windows(s.status())))
            head = self.db.info()['branches'][branch]['head']
            for who in order:
                env, box = self.api.open(branch, who)
                result[who + '_input'] = normalize(box.registry, env['payload'])
                result[who + '_graph'] = self.db._call('private_batch', node=head, keys=[root(who, 1) + 'graph'])
            snapshots.append(result)
        self.assertEqual(snapshots[0], snapshots[1])

    def test_revocation_and_opposite_resolution_order(self):
        s, main, original = self.begin()
        remote, box = self.remote(s)
        self.epochs['charlie'] = None
        s.invalidate_revoked()
        self.assertNotIn(box.registry.token, s.sessions)
        self.assertIn(original.registry.token, s.sessions)
        with self.assertRaises(PermissionError):
            s.answer(box.registry.token, reply('旧回执'))
        s.answer(original.registry.token, reply())
        a = s.resume(main)
        self.assertEqual(s.status()['window']['id'], remote)
        self.assertEqual(a, s.resume(main))
        self.assertEqual(self.facts()['world']['elapsed_minutes'], 600)

    def test_selective_undo_preserves_independent_lease(self):
        s, main, original = self.begin()
        prefix = self.db.info()['branches']['main']['head']
        remote, box = self.remote(s)
        with self.assertRaises(tasks.BadProposal):
            s.undo_window(main)
        s.undo_window(remote)
        self.assertEqual(self.db.info()['branches']['main']['head'], prefix)
        self.assertEqual([w['id'] for w in windows(s.status())], [main])
        with self.assertRaises(PermissionError):
            box.query_recall({'cue': '信的下落'})
        with self.assertRaises(PermissionError):
            s.answer(box.registry.token, reply())
        self.assertTrue(original.query_recall({'cue': '信的下落'})['rows'])
        s.answer(original.registry.token, reply())
        s.resume(main)
