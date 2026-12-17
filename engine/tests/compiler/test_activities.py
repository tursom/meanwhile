"""§7.5: one study, a real door and one transferable ledger."""

import json
from unittest.mock import patch

from runtime import tasks
from runtime.cognition_scheduler import CognitionScheduler
from test_native_facts import say
from test_recall_pages import turn
import timeline
from .test_cognition_scheduler import ConversationCase, reply
from .test_phenomenal import normalize
from tests.fixtures.study import StudyDomain


def proposal(operation, **args):
    return dict(graph_patch=dict(operations={}), action_attempts=[dict(operation=operation, arguments=args)])


class ActivityCase(ConversationCase):
    activity_domain = StudyDomain()

    def configure(self, facts):
        facts['scenes']['street']['name'] = '书房'
        facts['world']['location'] = '书房'
        facts['scenes']['entrance']['name'] = '走廊'
        for key, name in [('ledger', '账本'), ('letter', '信件')]:
            facts['items'][key] = dict(name=name, location=dict(scene='street', relation='at'))

    def begin(self, *, actors=('anna',), events=(), discovery=False, kind='search'):
        s = self.scheduler
        s.activities.install(room='street', passage='front', ledger='ledger',
                             letter='letter' if discovery else None, events=events)
        s.activities.advance(600)
        s.suspend(turn(say('ask', '可以开始了吗？'), minutes=0), through='ask', responders=actors)
        key = s.status()['window']['id']
        for who, env, box in reversed(s.dispatch(budget=len(actors))):
            args = dict(kind=kind, approach='careful', time_budget=10)
            if who == 'anna':
                args['intention_ref'] = env['payload']['pending_items'][0]['ref']
            s.answer(box.registry.token, proposal('activity.Start', **args))
        s.resume(key)
        return s

    def facts(self, s):
        return self.db.read(self.db.info()['branches'][s.branch]['head'])

    def payload(self, who, branch='main'):
        env, box = self.api.open(branch, who)
        return normalize(box.registry, env['payload'])[0]


class Study(ActivityCase):
    def test_split_equals_direct_and_reopen(self):
        s = self.begin()
        self.db.fork('split', self.db.info()['branches']['main']['head'])
        s.activities.advance(606)
        self.db.close()
        self.connect()
        s, split = self.scheduler, CognitionScheduler(self.api, 'split')
        for end in (602, 604, 606):
            split.activities.advance(end)
        direct, parts = self.facts(s), self.facts(split)
        for key in ('characters', 'scenes', 'items', 'passages', 'graph', 'world'):
            self.assertEqual(direct[key], parts[key], key)
        self.assertEqual(s.status()['activity'], split.status()['activity'])
        self.assertIn('ledger', direct['characters']['anna']['inventory'])
        for who in self.epochs:
            self.assertEqual(self.payload(who), self.payload(who, 'split'))
        s.activities.advance(610)
        self.assertEqual(s.status()['activity']['locks'], {})
        self.assertEqual(s.status()['activity']['entities']['@activity/search_1']['status'], 'completed')

    def test_competing_searches_and_hold(self):
        _, box = self.api.open('main', 'anna')
        self.api.submit('main', box.registry.token, dict(operations=dict(create=[dict(
            ref='$item', kind='subjective.Entity', content='随身物品', affordance='inventory.Hold')])))
        s = self.begin(actors=('anna', 'bob'))
        self.assertEqual(len(s.status()['activity']['entities']), 1)
        self.assertIn('activity.blocked', str(self.payload('bob')))
        s.suspend(turn(say('again'), minutes=0), through='again', responders=('anna',))
        key = s.status()['window']['id']
        (_, env, box), = s.dispatch(budget=1)
        item = env['payload']['self_identity'][0]['ref']
        s.answer(box.registry.token, proposal('inventory.Hold', item=item, hand='left'))
        s.resume(key)
        self.assertIn('没能拿出', str(self.payload('anna')))
        s.activities.advance(610)
        people = self.facts(s)['characters']
        self.assertEqual([k for k, p in people.items() if 'ledger' in p.get('inventory', [])], ['anna'])
        self.assertFalse(s.status()['activity']['locks'])

    def test_discovery_pauses_pending_judgment(self):
        s = self.begin(discovery=True)
        start = self.db.info()
        with patch.object(s, '_freeze', side_effect=PermissionError), self.assertRaises(PermissionError):
            s.activities.advance(610)
        self.assertEqual(self.db.info(), start)
        self.assertNotIn('search_drawer', self.facts(s)['scenes']['street']['details'])
        s.activities.advance(610)
        before = self.db.info()
        key = s.status()['window']['id']
        self.assertEqual(self.facts(s)['world']['elapsed_minutes'], 602)
        self.assertEqual(s.status()['activity']['entities']['@activity/search_1']['status'], 'paused')
        self.assertEqual(s.dispatch(budget=0), [])
        with self.assertRaises(tasks.Blocked):
            s.activities.advance(606)
        self.assertEqual(self.db.info(), before)
        self.db.close()
        self.connect()
        s = self.scheduler
        (_, env, box), = s.dispatch(budget=1)
        self.assertIn('visual.letter', str(env))
        s.answer(box.registry.token, proposal('activity.Decide', choice='continue'))
        s.resume(key)
        self.assertEqual(self.facts(s)['world']['elapsed_minutes'], 602)
        s.activities.advance(606)
        self.assertIn('ledger', self.facts(s)['characters']['anna']['inventory'])

    def test_no_bypass_or_forged_lock(self):
        s = self.begin()
        before = self.db.info()
        with self.assertRaises(ValueError):
            timeline.play(self.db, turn(minutes=6))
        settle = self.db._settle
        def corrupt(candidate, outcome, preview):
            raw = json.loads(outcome)
            raw['private'][tasks.COGNITION]['activity']['locks'].clear()
            return settle(candidate, json.dumps(raw), preview)
        with patch.object(self.db, '_settle', corrupt), self.assertRaises(ValueError):
            s.activities.advance(602)
        self.assertEqual(before, self.db.info())


class Corridor(ActivityCase):
    def configure(self, facts):
        super().configure(facts)
        facts['characters']['bob']['spatial']['scene'] = 'entrance'

    def test_interruption_preserves_drawer_and_undo(self):
        s = self.begin(events=[dict(actor='bob', kind='enter', at=604)])
        s.activities.advance(602)
        before = s.status()['activity']
        s.activities.advance(604)
        current = s.status()['activity']
        self.assertFalse(current['locks'])
        self.assertEqual(current['entities']['@activity/search_1']['status'], 'interrupted')
        self.assertIn('visual.open_drawer', str(self.payload('bob')))
        state = self.facts(s)
        self.assertIn('search_drawer', state['scenes']['street']['details'])
        self.assertEqual(state['characters']['bob']['spatial']['scene'], 'street')
        self.db.undo('main', self.db.info()['branches']['main'])
        self.assertEqual(s.status()['activity'], before)
        s.activities.advance(610)
        self.assertEqual(s.status()['activity'], current)
        env, box = self.api.open('main', 'anna')
        self.assertIn('activity.interrupted', str(env))
        self.assertIn('auditory.rustle', str(env))
        self.assertNotIn('ledger', str(env))
        self.assertFalse(box.query_recall(dict(cue='账本'))['rows'])
        self.assertEqual(self.facts(s)['items']['ledger']['location']['scene'], 'street')

    def test_footsteps_and_adjustment(self):
        s = self.begin(events=[dict(actor='bob', kind='footsteps', at=603), dict(actor='bob', kind='enter', at=604)])
        s.activities.advance(603)
        env, box = s.reflect('anna', budget=1)
        self.assertIn('auditory.footsteps', str(env))
        before = s.status()['activity']['entities']['@activity/search_1']
        self.assertEqual(before['status'], 'active')
        self.api.submit('main', box.registry.token, dict(operations={}, activity_adjustment=dict(approach='hasty')))
        after = s.status()['activity']['entities']['@activity/search_1']
        self.assertEqual(before['completed_checkpoints'], after['completed_checkpoints'])
        self.assertEqual([c['at'] for c in after['plan']['checkpoints']], [605, 607])
        heard = [r['amplitude'] for r in self.payload('bob')['new_perceptions'] if r['type'] == 'auditory.rustle']
        self.assertEqual(heard, ['high'])
        s.activities.advance(610)
        ended = s.status()['activity']['entities']['@activity/search_1']
        self.assertEqual((ended['status'], ended['committed_until']), ('interrupted', 604))
        self.assertEqual(ended['completed_checkpoints'], before['completed_checkpoints'])
        self.assertNotIn('ledger', self.facts(s)['characters']['anna']['inventory'])

    def test_entry_tie_precedes_shelf_and_deadline_releases(self):
        s = self.begin(events=[dict(actor='bob', kind='enter', at=606)])
        s.activities.advance(606)
        self.assertNotIn('ledger', self.facts(s)['characters']['anna']['inventory'])
        self.assertFalse(s.status()['activity']['locks'])


class Walk(ActivityCase):
    def configure(self, facts):
        super().configure(facts)
        facts['characters']['bob']['spatial']['scene'] = 'entrance'
        facts['passages']['front']['door'] = 'open'

    def test_walk_does_not_own_speech(self):
        s = self.begin(actors=('bob',), kind='walk')
        s.activities.advance(601)
        s.suspend(turn(say('talk'), minutes=0), through='talk', responders=['bob'])
        key = s.status()['window']['id']
        (_, _, box), = s.dispatch(budget=1)
        s.answer(box.registry.token, reply('马上到。'))
        self.assertEqual(s.resume(key)['outcomes'][0]['params']['words'], '马上到。')
        self.assertIn('character:bob/locomotion', s.status()['activity']['locks'])
        s.activities.advance(604)
        self.assertEqual(self.facts(s)['characters']['bob']['spatial']['scene'], 'street')
        self.assertFalse(s.status()['activity']['locks'])
