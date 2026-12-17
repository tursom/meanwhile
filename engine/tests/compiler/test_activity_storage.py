"""World facts, privileged links and execution state on distinct snapshot paths."""

from runtime import tasks
from native_db import temporary
from runtime.activities import ActivityDomains, CATALOG
from runtime.subjective_patch import audit_key, root
from test_native_facts import say
from test_recall_pages import turn
import story
import timeline
from tests.fixtures.darkroom import Darkroom
from tests.fixtures.study import StudyDomain
from worldgraph import WorldGraph
from .test_activities import ActivityCase, proposal
from .test_cognition_scheduler import reply
from .test_subjective_patch import PLAN


class ActivityStorage(ActivityCase):
    activity_domain = ActivityDomains(study=StudyDomain(), lab=Darkroom())

    def configure(self, facts):
        super().configure(facts)
        for who in ('bob', 'charlie'):
            facts['characters'][who]['spatial']['scene'] = 'bedroom'
        facts['components']['character:charlie'].pop('play.SensoryDeprivation')

    def setUp(self):
        super().setUp()
        self.scheduler.activities.install(study=dict(room='street', passage='front', ledger='ledger'),
                                          lab=dict(room='bedroom'))
        self.scheduler.advance(600)
        window, env, box = self.ask_local('anna')
        intent = env['payload']['pending_items'][0]['ref']
        self.scheduler.answer(box.registry.token, proposal('activity.Start', kind='search', approach='careful',
                                                         time_budget=10, intention_ref=intent))
        self.scheduler.resume(window)

    def ask_local(self, who):
        line = say('ask')
        if who == 'charlie':
            line['roles'] = dict(actor='character:bob', room='scene:bedroom')
        self.scheduler.suspend(turn(line, minutes=0), through='ask', responders=[who])
        key = self.scheduler.status()['window']['id']
        (_, env, box), = self.scheduler.dispatch(window_id=key, budget=1)
        return key, env, box

    def raw(self):
        head = self.db.info()['branches']['main']['head']
        return self.db.read(head), self.db._call('read', node=head, section='private')

    def test_world_and_private_namespaces(self):
        key, env, box = self.ask_local('charlie')
        state, private = self.raw()
        self.assertEqual(private[tasks.COGNITION]['window']['id'], key)
        self.assertNotIn('activity', private[tasks.COGNITION])
        self.assertNotIn('entities', private[CATALOG])
        self.assertNotIn(root('anna', 1) + 'audit', private)
        self.assertIn('grounded_in', str(private[audit_key('anna', 1)]))
        self.assertEqual(private['@engine/activity/intentions']['@activity/search_1']['node'], 'n1')
        for forbidden in (key, box.registry.token, PLAN, 'intention_ref', 'grounded_in', 'delivery_token'):
            self.assertNotIn(forbidden, str(state['graph']))
            self.assertNotIn(forbidden, str(env['payload']))
        self.assertNotIn(box.registry.token, str(private))
        graph = WorldGraph(state)
        head = self.db.info()['branches']['main']['head']
        context, _ = story.context_facts(state, timeline.local_reader(self.db, head))
        for field in ('activities', 'activity_facets'):
            self.assertNotIn(field, context['state']['graph'])
        for secret in (PLAN, key, box.registry.token, 'intention_ref', 'grounded_in', 'completed_checkpoints'):
            self.assertNotIn(secret, str(context))
        row, = graph.activities_in('street')
        self.assertEqual(row['id'], '@activity/search_1')
        self.assertNotIn('checkpoints', row)
        self.assertNotIn('ledger', str(row))
        self.scheduler.answer(box.registry.token, reply())
        self.scheduler.resume(key)

    def test_no_preseeded_privileged_state(self):
        db = temporary()
        self.addCleanup(db.close)
        for key in ('@engine/bindings/anna/1', '@engine/visibility/anna/1', tasks.COGNITION):
            with self.assertRaisesRegex(ValueError, 'protected opening records'):
                db._call('start', save_id='forged', state=dict(step=0), private={key: {}}, summary={})

    def test_observer_gets_only_the_committed_rustle(self):
        self.epochs['tursom'] = 'observer-1'
        self.api.enable('main', 'tursom')
        self.scheduler.advance(602)
        env, _ = self.api.open('main', 'tursom')
        signal, = env['payload']['new_perceptions']
        self.assertEqual((signal['type'], signal['amplitude']), ('auditory.rustle', 'low'))
        self.assertEqual(set(signal), {'type', 'amplitude', 'ref'})
        for private in ('ledger', 'shelf', 'intention_ref', PLAN, 'checkpoints', '@activity/'):
            self.assertNotIn(private, str(env['payload']))

    def test_independent_cursors_reopen_and_undo(self):
        key, _, box = self.ask_local('charlie')
        self.scheduler.answer(box.registry.token, proposal('activity.Start', kind='develop', amplitude='high', time_budget=12))
        self.scheduler.resume(key)
        search, lab = '@activity/search_1', '@activity/develop_2'
        self.scheduler.advance(606, activity_id=search)
        state, _ = self.raw()
        self.assertEqual(state['graph']['activities'][lab]['committed_until'], 600)
        self.assertIn('ledger', state['characters']['anna']['inventory'])
        self.assertIn('auditory.rustle', str(state['graph']['activity_facets']))
        self.db.close()
        self.connect()
        self.scheduler.advance(608, activity_id=lab)
        state, _ = self.raw()
        nodes = state['graph']['activities']
        self.assertEqual((nodes[search]['committed_until'], nodes[lab]['committed_until']), (606, 608))
        self.assertEqual(nodes[lab]['status'], 'completed')
        self.assertNotIn('scene:bedroom/tank', self.scheduler.status()['activity']['locks'])
        self.db.undo('main', self.db.info()['branches']['main'])
        state, _ = self.raw()
        self.assertEqual(state['graph']['activities'][search], nodes[search])
        self.assertEqual(state['graph']['activities'][lab]['committed_until'], 606)
        self.assertEqual(self.scheduler.status()['activity']['locks']['scene:bedroom/tank'], lab)
        self.assertEqual(self.scheduler.status()['activity']['locks']['item:ledger'], search)
        self.assertIn('ledger', state['characters']['anna']['inventory'])
        self.scheduler.advance(608, activity_id=lab)
        env, _ = self.api.open('main', 'charlie')
        self.assertIn('activity.completed', str(env['payload']['new_perceptions']))
        self.scheduler.advance(610)
        state, _ = self.raw()
        self.assertEqual(state['world']['elapsed_minutes'], 610)
        self.assertFalse(self.scheduler.status()['activity']['locks'])
