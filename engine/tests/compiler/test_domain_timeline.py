"""Joint story and private-scope settlement with a verified offline deployment."""

from contextlib import closing
from dataclasses import replace

from meanwhile_native import ConflictError
import native_scopes as scopes
from native_story import Story
from runtime.persistent import PersistentRuntime
from runtime.store import TimelineStore
from runtime.tasks import BadProposal
import timeline
from .test_store import BoundStoryTest


class DomainTimelineTest(BoundStoryTest):
    def test_three_years_after_database_reopen(self):
        # The redstone fixture's Mick owns the episode, its clock and its journal.
        sid, episode = 's2', 'f6'

        def anchor(tick, stability):
            return dict(f3=100, f4=stability, f5=tick)

        def advance(delta):
            return dict(scope=sid, op='advance', metric='m0', delta=delta)

        commands = {
            'listen': [dict(scope='s0', op='assign', fields=dict(f0=88, f1=85, f2=5)),
                       dict(scope=sid, op='window', routes=[1], arbitration='a0')],
            'rehearse': [advance(120), dict(scope=sid, op='assign', fields=anchor(120, 12)),
                         advance(240), dict(scope=sid, op='assign', fields=anchor(360, 16))],
            'later': [advance(735)],
        }
        selection = dict(details=dict(reading=773), summary='clatter', edge='alarm')
        initial = {sid: dict(fields=anchor(0, 8), holdings={'a0': 82}, selections={episode: selection})}
        self.start('redstone', initial=initial, plan=lambda actor, intent, evidence: commands[intent['input']],
                   project=lambda read: dict(text='Remembered.' if read(sid).get('journals') else 'Quiet.'))
        early = self.play('first', 'listen')['result']
        middle = self.play('second', 'rehearse')['result']
        self.db.fork('earlier', middle['node'])
        self.db.close()

        with closing(Story(self.path, binding=self.binding)) as story:
            turn = self.binding.turn
            store = TimelineStore(story)

            def mick(branch):
                runtime = PersistentRuntime.open(turn.ir, turn.authority, store, branch, contracts=turn.contracts)
                return runtime.view(sid)

            earlier = mick('earlier')
            self.assertEqual(earlier['metrics']['m2'], 100)
            self.assertEqual(earlier['selections'][episode], selection)
            self.assertNotIn('epistemic_source', str(earlier))
            self.assertIn('private-assessment', str(earlier['journals']))
            last = timeline.play(story, dict(input='later'))
            current = mick('main')
            self.assertEqual((current['metrics']['m0'], current['metrics']['m2']), (1095, 55))
            self.assertEqual(current['selections'][episode], dict(summary='clatter', edge='alarm'))
            self.assertEqual(current['journals'], earlier['journals'])
            self.assertEqual(mick('earlier'), earlier)
            first = timeline.reader(story, early['node']).get(scopes.CONTENT + sid)[1]
            self.assertEqual(first['selections'][episode]['details']['reading'], 773)
            self.assertNotIn('private-assessment', str(story.read(last)))
            self.assertEqual(len(self.calls), 1)

    def test_native_outside_transaction_and_replay(self):
        self.start()
        initial = self.private(0)
        preview = self.play('report', 'assess', preview=True)
        self.assertFalse(preview['published'])
        self.assertFalse(self.calls)
        self.assertEqual(self.db.info(), self.opening)
        self.assertEqual(self.private(0), initial)
        self.assertIsNone(self.db.receipt('report'))

        def publish(finish):
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(self.db.info(), self.opening)
            with self.db:
                self.db.begin(write=True)
                return finish()

        result = self.play('report', 'assess', publish=publish)['result']
        self.assertEqual((result['node'], result['revision']), (1, 1))
        self.assertIn('Assessed.', result['rendered'])
        private = self.private(result['node'])
        resolved, = private[scopes.EXEC]['resolved'].values()
        self.assertEqual(resolved['result'], dict(text='private-assessment', epistemic_source='inferred'))
        gen, hq = private[scopes.CONTENT + resolved['scope']]
        self.assertEqual(gen, resolved['gen'])
        self.assertEqual(hq['interpretations']['f3'][0]['result'], dict(text='private-assessment'))
        self.assertNotIn('delivery_token', str(private))
        for public in (result, self.db.read(1), self.db.receipt('report')):
            for marker in ('private-assessment', 'epistemic_source', scopes.PREFIX):
                self.assertNotIn(marker, str(public))

        self.db.undo('main', self.db.info()['branches']['main'])
        undone = self.db.info()
        self.assertEqual(self.store.load('main')['execution'], initial[scopes.EXEC])
        self.assertEqual(self.play('report', 'assess', expected=self.base), dict(replayed=True, result=result))
        with self.assertRaises(ConflictError):
            self.play('report', 'urgent', expected=self.base)
        self.assertEqual(self.db.info(), undone)
        self.assertEqual(self.private(1), private)
        self.assertEqual(len(self.calls), 1)

    def test_bad_answer_then_retry_costs_exactly_one_world_turn(self):
        self.start()
        before = self.db.read(0)
        private = self.private(0)
        self.bad_answer = True
        with self.assertRaises(BadProposal):
            self.play('retry', 'assess')
        self.assertEqual(self.db.info(), self.opening)
        self.assertEqual(self.db.read(0), before)
        self.assertEqual(self.private(0), private)
        self.assertIsNone(self.db.receipt('retry'))
        self.bad_answer = False
        result = self.play('retry', 'assess')['result']
        self.assertEqual(self.play('retry', 'assess', expected=self.base), dict(replayed=True, result=result))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(list(timeline.nodes(self.db)), [(0, None, 0), (1, 0, 1)])
        after = self.db.read(result['node'])
        self.assertEqual(after['tracking']['turn'], before['tracking']['turn'] + 1)
        self.assertEqual(after['world']['elapsed_minutes'], before['world']['elapsed_minutes'] + 1)
        execution = self.private(1)[scopes.EXEC]
        self.assertFalse(execution['pending'])
        self.assertEqual(len(execution['resolved']), 1)

    def test_revocation_between_inference_and_publication_discards_both(self):
        self.start()
        original = self.private(0)

        def revoke(finish):
            self.assertEqual(len(self.calls), 1)
            self.access = replace(self.access, write=frozenset())
            return finish()

        with self.assertRaises(PermissionError):
            self.play('revoked', 'assess', publish=revoke)
        self.assertEqual(self.db.info(), self.opening)
        self.assertEqual(self.private(0), original)
        self.assertIsNone(self.db.receipt('revoked'))

    def test_live_grants_and_program_identity_required_for_play_and_replay(self):
        self.start()
        result = self.play('original', 'assess')['result']
        info = self.db.info()
        binding, access = self.binding, self.access
        for other in (None, replace(binding, app='other'),
                      replace(binding, turn=replace(binding.turn, ref='reports/2'))):
            with self.subTest(app=getattr(other, 'app', None)), closing(Story(self.path, binding=other)) as peer:
                with self.assertRaises(PermissionError):
                    peer.play(dict(input='assess', minutes=1), branch='main', expected=self.base,
                              request_id='original')
                with self.assertRaises(PermissionError):
                    peer.play(dict(input='assess'), branch='main', expected=info['branches']['main'],
                              request_id='foreign')
        self.allowed = False
        with self.assertRaises(PermissionError):
            self.play('original', 'assess', expected=self.base)
        self.allowed = True
        for denied in (replace(access, write=frozenset()),
                       replace(access, read=frozenset(ref for ref in access.read if ref[0] != 's0'))):
            self.access = denied
            with self.assertRaises(PermissionError):
                self.play('original', 'assess', expected=self.base)
            with self.assertRaises(PermissionError):
                self.play('denied')
        self.access = access
        self.assertEqual(self.play('original', 'assess', expected=self.base)['result'], result)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.db.info(), info)
        self.assertIsNone(self.db.receipt('foreign'))
        self.assertIsNone(self.db.receipt('denied'))
