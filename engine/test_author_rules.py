"""Author laws use real native outcomes, policy checks and the ordinary turn boundary."""

from copy import deepcopy
import unittest
from unittest.mock import patch

import author_rules as laws
import authoring
from native_db import temporary
import state
from test_rewriting import pay
import timeline


ANNA = 'character:anna'
STAMINA = {'target': ANNA, 'field': 'body.stamina.current'}
SCORE = {'target': 'status:score', 'field': 'value'}
TURN = {'kind': 'turn'}


def rule(key, effect, when=TURN, *conditions):
    return dict(op='rule', id=key, when=when, conditions=list(conditions), effect=effect)


def status(key, **extra):
    return {'op': 'status', 'id': key, 'label': '标记', 'target': ANNA, 'policy': 'rule_only', **extra}


def manage(data, *ops):
    return authoring.apply(data, {'intent': '测试世界法则', 'operations': list(ops)})


def turn(minutes=0, **extra):
    return {'input': '观察', 'narration': '时间流逝。', 'minutes': minutes, **extra}


def score(data):
    return authoring.get_value(data, **SCORE)


class AuthorRulesTest(unittest.TestCase):
    def setUp(self):
        self.root = state.initial()
        self.root['author'] = {'avatars': {}, 'rules': {}, 'statuses': {}}

    def test_every_carry_across_midnight_preview_fork_and_replace(self):
        timer = rule('pulse', dict(op='add', value=2, **SCORE), dict(kind='every', minutes=10))
        authoring.put_status(self.root, status('score', value=0))
        laws.apply(self.root, timer)
        self.root['world']['clock'] = '23:57'
        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, state.normalize(self.root))
        first = timeline.play(db, turn(7))
        before = timeline.load(db, first)
        self.assertEqual(before['author']['rules']['pulse']['remainder'], 7)
        preview = timeline.reader(db, first).preview(turn(25))
        after = timeline.load(db, timeline.play(db, turn(25)))
        self.assertEqual(after['author'], preview['author'])
        self.assertEqual(score(after), 6)
        self.assertEqual(after['author']['rules']['pulse']['remainder'], 2)
        self.assertEqual(before, timeline.load(db, first))
        timeline.mark(db, '另一条线', first, branch=True)
        self.assertEqual(score(timeline.load(db, timeline.play(db, turn(3)))), 2)
        replaced = manage(before, timer)
        self.assertEqual(score(state.advance(replaced, turn(3))), 0)

    def test_large_jump_has_one_write_and_no_replay(self):
        data = manage(self.root, status('score', value=0), rule('a', dict(op='add', value=-2, **SCORE),
                      dict(kind='every', minutes=3), dict(op='missing_status', id='paused')))
        with patch.object(authoring, 'set_value', wraps=authoring.set_value) as write:
            after = state.advance(data, turn(10**9))
            self.assertEqual(write.call_count, 1)
        self.assertEqual(score(after), -2 * (10**9 // 3))
        paused = state.advance(manage(after, status('paused')), turn(5))
        self.assertEqual(score(paused), score(after))
        self.assertEqual(paused['author']['rules']['a']['remainder'], 0)
        resumed = manage(paused, {'op': 'remove_status', 'id': 'paused'})
        self.assertEqual(score(state.advance(resumed, turn(2))), score(after))

    def test_floor_after_native_and_other_effects_expiry_before_conditions(self):
        floor = rule('a_floor', dict(op='prevent_decrease', **STAMINA), TURN, dict(op='has_status', id='awake'))
        data = manage(self.root, floor, status('awake', minutes=10), rule('z_cost', dict(op='add', value=-1, **STAMINA)))
        self.assertEqual(data['tracking']['turn'], 0)
        self.assertEqual(authoring.get_value(data, **STAMINA), 60)
        def change(n):
            return turn(0, changes={'characters': {'anna': {'body': {'stamina': {'current': n}}}}})
        protected = state.advance(data, change(20))
        self.assertEqual(authoring.get_value(protected, **STAMINA), 60)
        gained = state.advance(protected, change(80))
        self.assertEqual(authoring.get_value(gained, **STAMINA), 79)
        expired = state.advance(gained, turn(10))
        self.assertEqual(authoring.get_value(expired, **STAMINA), 78)
        self.assertNotIn('awake', expired['author']['statuses'])

    def test_new_graph_event_and_ordered_status_effects(self):
        data = manage(self.root, status('score', value=0),
                      rule('b_score', dict(op='set', value=8, **SCORE), TURN, dict(op='has_status', id='flower'),
                           dict(op='ge', value=60, **STAMINA)),
                      rule('a_grant', status('flower', minutes=10, stacking='refresh'), dict(kind='event', id='rain')),
                      rule('c_reset', dict(op='remove_status', id='flower'), TURN, dict(op='eq', value=8, **SCORE)))
        def rain(summary):
            return turn(1, graph={'events': {'rain': {'summary': summary}}})
        fired = state.advance(data, rain('下雨了'))
        self.assertEqual(score(fired), 8)
        self.assertNotIn('flower', fired['author']['statuses'])
        reset = manage(fired, dict(op='set', value=0, **SCORE))
        edited = state.advance(reset, rain('雨声'))
        self.assertEqual(score(edited), 0)
        deleted = state.advance(edited, turn(graph={'events': {'rain': None}}))
        self.assertEqual(score(state.advance(deleted, rain('又下雨了'))), 8)

    def test_only_successful_action_receipts_with_bound_roles(self):
        self.root['characters']['anna']['cash'] = 10
        trigger = dict(kind='action', type='economy.Paid', roles={'actor': ANNA})
        data = manage(self.root, status('score', value=0), rule('earn', dict(op='add', value=2, **SCORE), trigger))
        with self.assertRaises(ValueError):
            state.advance(data, turn(actions=[pay('first', 1), pay('bad', 100)]))
        self.assertEqual(score(data), 0)
        paid = state.advance(data, turn(actions=[pay('first', 1), pay('second', 1), pay('back', 1, 'tursom', 'anna')]))
        self.assertEqual(score(paid), 4)
        self.assertEqual(score(state.advance(paid, turn())), 4)
        with self.assertRaises(ValueError):
            state.advance(data, turn(outcomes=paid['turn']['outcomes']))

    def test_missing_and_reused_entity_do_not_capture_old_rule(self):
        declare = rule('energy', dict(op='add', value=2, **STAMINA))
        laws.apply(self.root, declare)
        absent = deepcopy(self.root)
        del absent['characters']['anna']
        laws.validate(absent)
        self.assertFalse(laws.settle(self.root, absent))
        self.assertEqual(absent['author']['rules']['energy']['fault'], 'unavailable')
        returned = deepcopy(self.root)
        returned['generations'][ANNA] += 1
        self.assertFalse(laws.settle(absent, returned))
        self.assertEqual(returned['author']['rules']['energy']['fault'], 'stale')
        laws.apply(returned, declare)
        self.assertEqual(laws.settle(absent, returned), {(ANNA, STAMINA['field'])})
        self.assertEqual(authoring.get_value(returned, **STAMINA), 62)

    def test_expired_status_value_and_rejected_writes_are_recoverable(self):
        data = manage(self.root, status('score', value=1, max=1, minutes=1),
                      rule('overflow', dict(op='add', value=1, **SCORE)),
                      rule('no_money', dict(op='set', target=ANNA, field='cash', value=999)))
        rejected = state.advance(data, turn())
        self.assertEqual(score(rejected), 1)
        self.assertEqual(rejected['characters']['anna']['cash'], data['characters']['anna']['cash'])
        self.assertEqual([v['fault'] for v in rejected['author']['rules'].values()], ['rejected'] * 2)
        expired = state.advance(rejected, turn(1))
        self.assertNotIn('score', expired['author']['statuses'])
        recovered = state.advance(manage(expired, status('score', value=3)), turn())
        self.assertEqual(score(recovered), 4)
        self.assertNotIn('fault', recovered['author']['rules']['overflow'])

    def test_cascade_denied_does_not_leave_partial_deletion(self):
        data = manage(self.root, status('parent'), status('child', target='status:parent', policy='author_only'),
                      rule('clear', dict(op='remove_status', id='parent')))
        result = state.advance(data, turn())
        self.assertEqual(data['author']['statuses'], result['author']['statuses'])
        self.assertEqual(result['author']['rules']['clear']['fault'], 'rejected')

    def test_final_validation_failure_can_be_repaired_without_firing_rules(self):
        data = manage(self.root, rule('bad', dict(op='set', target=ANNA, field='gaze', value='unknown')))
        with self.assertRaises(ValueError):
            state.advance(data, turn())
        fixed = manage(data, dict(op='remove_rule', id='bad'))
        self.assertEqual(fixed['tracking']['turn'], 0)
        self.assertFalse(state.advance(fixed, turn())['author']['rules'])
        self.assertIn('bad', data['author']['rules'])

    def test_strict_management_only_and_read_only_runtime_fields(self):
        law = dict(op='rule', id='fog', text='钟声只能穿透一层雾。')
        laws.apply(self.root, law)
        ok = rule('fog', dict(op='add', value=1, **STAMINA), dict(kind='every', minutes=5))
        for bad in [dict(law, script='print(1)'), dict(ok, remainder=4), dict(ok, bindings={}),
                    dict(ok, when=dict(kind='action', type='made.Up')), dict(ok, when=dict(kind='every', minutes=0)),
                    dict(ok, when=dict(kind='every', minutes=True)), dict(ok, effect=dict(op='add', value=True, **SCORE)),
                    dict(ok, effect=dict(op='set', target='status:x', field='policy', value='normal')),
                    dict(ok, effect=dict(op='set', target=ANNA, field='missing', value=True)),
                    dict(ok, conditions=[dict(op='missing_status', id='x')] * 9), dict(ok, effect=status('x', minutes=0)),
                    dict(op='remove_rule', id='unknown'), dict(op='rule', id='empty')]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                laws.apply(self.root, bad)
        self.assertEqual(self.root['author']['rules']['fog'], {'text': law['text']})
        for draft in [turn(rules={'fog': None}), turn(changes={'author': {'rules': {}}})]:
            with self.assertRaises(ValueError):
                state.advance(self.root, draft)
        laws.apply(self.root, ok)
        raw = self.root['author']['rules']['fog']
        for key, value in [('remainder', 5), ('bindings', {}), ('script', 'x')]:
            with patch.dict(raw, {key: value}), self.assertRaises(ValueError):
                laws.validate(self.root)
        for i in range(laws.LIMIT - 1):
            laws.apply(self.root, dict(law, id=f'r{i}'))
        with self.assertRaises(ValueError):
            laws.apply(self.root, dict(law, id='one_more'))
        laws.apply(self.root, law)
        laws.validate(self.root)
