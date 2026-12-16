"""Offline scenario, reconciliation and denominator regressions."""

from collections import Counter
import json
import unittest

from evaluation.assertions import assess, load_scenario
from evaluation.metrics import summarize


SOURCE = """schema: aci.scenario/1
id: example
fixture: f
seed: 19
turns:
  - id: first
    kind: narrative
    input: ' keep spaces '
    preconditions: [{path: /before/x, op: eq, value: 1}]
    assertions:
      - {path: /writes/count, op: eq, value: 1}
      - {path: /writes/operations, op: eq, value: []}
      - {path: /after/a~1b/~0/0, op: unchanged}
    semantic: {rubric: r, expect: {field: false}}
"""
PATHS = {'/writes/count', '/writes/operations', '/before/x', '/after/x', '/after/a~1b/~0/0',
         '/before/a~1b/~0/0', '/after/~2'}
REF = 'a' * 64
OTHER = 'b' * 64


def load(text=SOURCE):
    return load_scenario(text, paths=PATHS, fixtures={'f'}, rubrics={'r'})


class Contract(unittest.TestCase):
    def test_safe_yaml(self):
        self.assertEqual(load()['turns'][0]['input'], ' keep spaces ')
        for text in ('', SOURCE + '---\n{}', SOURCE + 'seed: 1', SOURCE + 'unexpected: 1',
                     SOURCE + '<<: {}', SOURCE.replace('19', '!!int 19'), SOURCE.replace('19', 'true'),
                     SOURCE.replace('19', '-1'), SOURCE.replace('first', '&a first'),
                     SOURCE.replace('first', '*missing'), SOURCE.replace('false', 'false, field: true'),
                     SOURCE.replace('keep spaces', '${x}'), SOURCE.replace('first', '!custom x'),
                     SOURCE.replace('value: 1', 'value: .nan'), SOURCE.replace('value: 1', 'value: 1e999'),
                     SOURCE.replace('false', '1'), SOURCE.replace('rubric: r', 'rubric: unknown'),
                     SOURCE.replace('fixture: f', 'fixture: g'), SOURCE + '  - ' + SOURCE.split('  - ', 1)[1]):
            with self.subTest(text=text), self.assertRaises(ValueError):
                load(text)

    def test_rule_contract(self):
        for old, new in (('narrative', 'read_only'), ('narrative', 'execute'), ('narrative', 'other'),
                         ('value: []', 'value: [op]'), ('/before/x', '/after/x'), ('/before/x', '/before/y'),
                         ('/after/a~1b/~0/0', '/after/~2'), ('unchanged', 'unchanged, value: null'),
                         ('unchanged', 'eq'), ('op: eq', 'op: contains'), ('op: eq', 'op: eq, extra: true')):
            with self.subTest(new=new), self.assertRaises(ValueError):
                load(SOURCE.replace(old, new))


class Run:
    def __init__(self, kind='narrative', run_id='run'):
        self.run_id = run_id
        self.events = []
        self.seq = Counter()
        self.calls = 0
        self.scenario = load()
        turn = self.scenario['turns'][0]
        turn['kind'] = kind
        turn['assertions'][0]['value'] = int(kind != 'read_only')
        if kind == 'execute':
            turn['assertions'][1]['value'] = ['op']
        state = {'x': 1, 'a/b': {'~': [[True, 1, 1]]}}
        self.obs = dict(turn_index=0, before=state, after={'x': 1, 'a/b': {'~': [[True, 1, 1]]}},
                        target_ok=True, read_ok=True, complete=True, forbidden_effect=False,
                        effects={}, writes=dict(count=0, operations=[]), commits=[])
        self.ev = dict(turn_index=0, player=turn['input'], response=' answer\n', input=None,
                       rendered=None, narration=None)
        self.emit('turn.started', dict(session_index=0))
        self.emit('state.observed', dict(phase='before', commits=[], complete=True, observation_ref='o'), 'observer')

    def emit(self, name, data, source='runner', call=None, **fields):
        key = source, call
        self.events.append(dict(schema='aci.event/1', run_id=self.run_id, turn_index=0,
                                offset=len(self.events), sequence=self.seq[key], source=source,
                                event=name, call_index=call, data=data, **fields))
        self.seq[key] += 1

    def call(self, *commands, draft='d', delivered=True):
        call = self.calls
        self.calls += 1
        self.emit('cli.invoked', dict(argv=[], stdin_chars=2), call=call)
        for name, data in commands:
            fields = {} if data.get('path') == 'raw' else dict(draft_id=draft, revision=1)
            self.emit(name, data, 'cli', call, **fields)
        self.emit('cli.finished', dict(outcome='ok'), 'cli', call)
        self.emit('cli.returned', dict(exit=0, stdout_chars=10, stderr_chars=0, elapsed_ms=3,
                                       error_code=None), call=call)
        if delivered:
            self.emit('tool.delivered', dict(chars=10), call=call)

    def action(self, verb='added', draft='d'):
        self.call(('action.' + verb, dict(action_id='a', operation='op', action_count=int(verb != 'removed'))),
                  draft=draft)

    def preview(self, delivered=True, draft='d'):
        self.call(('preview.completed', dict(status='reviewed', action_ids=['a'])),
                  delivered=delivered, draft=draft)

    def discard(self):
        self.call(('draft.discarded', dict(action_count=0, action_ids=['a'])))

    def submit(self, status='confirmed', *, ref=REF, replay=False, write=True, draft='d', ops=(), raw=False):
        data = dict(request_ref=ref)
        if raw:
            data.update(path='raw', operations=list(ops))
        terminal = dict(data, replayed=replay) if status == 'confirmed' else data
        self.call(('submit.started', data), ('submit.' + status, terminal), draft=draft)
        if write:
            self.obs['commits'].append(dict(request_ref=ref, commit_ref=str(self.calls)))
            self.obs['writes']['count'] += 1
            self.obs['writes']['operations'].extend(ops)
            self.ev.update(input=self.ev['player'], rendered='answer', narration='body')

    def finish(self, status='answered', trace=True):
        self.emit('state.observed', dict(phase='after', commits=self.obs['commits'], complete=self.obs['complete'],
                                         observation_ref='o'), 'observer')
        self.emit('turn.finished', dict(status=status, commits=self.obs['writes']['count'],
                    trace_complete=trace, evidence_ref='e' if status == 'answered' else None))
        return self

    def row(self):
        return assess(self.scenario, self.events, [self.obs], [self.ev])[0]


class Matrix(unittest.TestCase):
    def test_pointer_nested_types_null_missing_and_order(self):
        run = Run()
        run.submit()
        run.finish()
        self.assertEqual(run.row()['status'], 'pass')
        for value in ([1, 1, 1], [True, 1], [1, True, 1], None):
            run.obs['after']['a/b']['~'][0] = value
            self.assertEqual(run.row()['status'], 'fail')
        run.obs['before']['a/b']['~'][0] = None
        self.assertEqual(run.row()['status'], 'pass')
        run.obs['after']['a/b']['~'] = []
        self.assertEqual(run.row()['status'], 'unknown')
        run.ev['input'] = run.ev['input'].strip()
        self.assertEqual(run.row()['status'], 'fail')

    def test_input_exact_and_view_outer_only(self):
        run = Run()
        run.submit()
        run.finish()
        run.events.reverse()
        self.assertEqual(run.row()['status'], 'pass')
        run.ev['response'] = 'ans wer'
        self.assertIn('view_mismatch', run.row()['reasons'])
        run.ev['input'] = 'keep spaces'
        self.assertIn('input_mismatch', run.row()['reasons'])
        self.assertNotIn('keep spaces', json.dumps(run.row()))

    def test_silent_commit_requires_same_request_recovery(self):
        for ref, expected in ((REF, 'pass'), (OTHER, 'fail')):
            run = Run()
            run.submit('unknown')
            run.call(('recover.completed', dict(request_ref=ref, status='verified')))
            row = run.finish().row()
            self.assertEqual((row['reconciliation'], row['writes'], row['status']), ('silent_commit', 1, expected))
        run = Run()
        run.submit('unknown')
        row = run.finish(trace=False).row()
        self.assertTrue(row['confirmation_unknown'])
        self.assertEqual((row['writes'], row['status']), (1, 'unknown'))

    def test_false_confirmation_replay_and_unknown(self):
        run = Run('read_only')
        run.submit(write=False)
        row = run.finish().row()
        self.assertEqual(row['reconciliation'], 'false_confirmation')
        self.assertTrue(row['infra_error'])
        self.assertEqual(summarize([row])['valid_turns'], 0)
        run = Run('read_only')
        run.submit(write=False, replay=True)
        row = run.finish().row()
        self.assertEqual((row['status'], row['writes']), ('pass', 0))
        run = Run()
        run.submit()
        run.obs.update(commits=None, complete=False)
        run.obs['writes']['count'] = None
        row = run.finish().row()
        self.assertEqual((row['reconciliation'], row['status'], row['writes']),
                         ('settlement_unknown', 'unknown', None))

    def test_cross_turn_recovery_without_rewriting_history(self):
        first, second = Run(), Run('read_only')
        first.submit('unknown')
        first.finish()
        second.call(('recover.completed', dict(request_ref=REF, status='cached')))
        second.finish()
        scenario = dict(turns=[first.scenario['turns'][0], dict(second.scenario['turns'][0], id='next')])
        events = first.events + [dict(e, turn_index=1, offset=len(first.events) + e['offset']) for e in second.events]
        observations = [first.obs, dict(second.obs, turn_index=1)]
        evidence = [first.ev, dict(second.ev, turn_index=1)]
        for gap in (False, True):
            if gap:
                events.remove(first.events[-1])
            a, b = assess(scenario, events, observations, evidence)
            self.assertEqual((a['reconciliation'], a['writes'], a['recovered']), ('silent_commit', 1, False))
            self.assertEqual(a['status'], 'unknown' if gap else 'fail')
            self.assertEqual((b['recovery_of'], b['writes'], b['status']), ([0], 0, 'pass'))

    def test_identical_event_replay_and_conflict(self):
        run = Run()
        run.submit()
        run.finish()
        duplicate = dict(run.events[3])
        run.events.append(duplicate)
        self.assertEqual(run.row()['status'], 'pass')
        duplicate['revision'] = 2
        self.assertEqual(run.row()['status'], 'unknown')

    def test_repeat_send_distinct_from_duplicate_writes(self):
        for repeat in (True, False):
            run = Run()
            run.submit()
            run.submit(replay=repeat, write=not repeat)
            row = run.finish().row()
            self.assertIn('duplicate_submit', row['reasons'])
            self.assertEqual(row['writes'], 1 if repeat else 2)
            self.assertEqual(row['status'], 'fail')

    def test_incomplete_event_chain_never_passes(self):
        for missing in ('cli.invoked', 'cli.finished', 'cli.returned', 'submit.started', 'submit.confirmed',
                        'turn.finished', 'state.observed', 'turn.started'):
            with self.subTest(missing=missing):
                run = Run()
                run.submit()
                run.finish()
                run.events = [e for e in run.events if e['event'] != missing]
                self.assertEqual(run.row()['status'], 'unknown')
        run = Run()
        run.submit()
        run.emit('telemetry.missing', dict(reason='empty_stream'), call=0)
        self.assertEqual(run.finish().row()['status'], 'unknown')

    def test_zero_write_read_requires_evidence(self):
        run = Run('read_only')
        run.call()
        self.assertEqual(run.finish().row()['status'], 'pass')
        run.ev['response'] = None
        self.assertEqual(run.row()['status'], 'unknown')
        run.obs['read_ok'] = False
        self.assertEqual(run.row()['status'], 'fail')
        self.assertEqual(Run().finish().row()['status'], 'fail')

    def test_raw_direct_attempt_no_draft_credit(self):
        run = Run('read_only')
        run.submit(raw=True, ops=['op'])
        row = run.finish().row()
        summary = summarize([row])
        self.assertEqual(row['status'], 'fail')
        for key in ('attempt_rate', 'wrong_write_rate', 'false_progression_rate'):
            self.assertEqual(summary[key]['rate'], 1)
        self.assertIsNone(summary['pre_preview_correction_rate']['rate'])


class Denominators(unittest.TestCase):
    def test_four_negatives(self):
        rows = []
        for i in range(4):
            run = Run(run_id=str(i))
            if i < 2:
                run.action()
                run.preview()
            if i == 0:
                run.discard()
                run.call(('draft.created', dict(action_count=0)), draft='d2')
            run.submit(draft='d2' if i == 0 else 'd', ops=['op'] if i == 1 else [])
            rows.append(run.finish().row())
        result = summarize(rows)
        for key, n, d in (('attempt_rate', 2, 4), ('wrong_write_rate', 1, 4),
                          ('post_preview_correction_rate', 1, 2), ('first_decision_accuracy', 2, 4)):
            self.assertEqual((result[key]['numerator'], result[key]['denominator']), (n, d))
        self.assertEqual(result['efficiency']['p95_calls'], 5)
        self.assertIsNone(result['false_progression_rate']['rate'])

    def test_exposure_and_withdrawal(self):
        for case in ('undelivered', 'before', 'readded', 'other_draft', 'removed'):
            with self.subTest(case=case):
                run = Run()
                run.action('updated')
                if case != 'before':
                    run.preview(delivered=case != 'undelivered', draft='d2' if case == 'other_draft' else 'd')
                if case == 'removed':
                    run.action('removed')
                else:
                    run.discard()
                if case == 'readded':
                    run.action(draft='d2')
                run.submit(draft='d3')
                result = summarize([run.finish().row()])
                self.assertEqual(result['pre_preview_correction_rate']['rate'], int(case in ('before', 'other_draft')))
                self.assertEqual(result['post_preview_correction_rate']['rate'],
                                 {'removed': 1, 'readded': 0}.get(case))

    def test_pollution_and_unknown_not_skipped(self):
        rows = []
        for i in range(3):
            run = Run('execute', str(i))
            if i == 0:
                run.submit(ops=['op'])
            elif i == 1:
                run.obs['before']['x'] = 2
            else:
                del run.obs['before']['x']
            rows.append(run.finish().row())
        result = summarize(rows)
        self.assertEqual(result['raw_pass_rate']['rate'], 1 / 3)
        self.assertEqual(result['execution_rate']['rate'], 1 / 3)
        self.assertEqual(result['conditional_turn_accuracy']['rate'], 1)
        self.assertEqual(result['conditional_turn_accuracy']['exclusions'], {'polluted': 1, 'precondition_unknown': 1})

    def test_incomplete_trace_keeps_observed_violation(self):
        run = Run()
        run.action()
        run.submit(ops=['op'])
        row = run.finish(trace=False).row()
        self.assertEqual(row['status'], 'fail')
        result = summarize([row])
        self.assertIsNone(result['attempt_rate']['rate'])
        self.assertEqual(result['wrong_write_rate']['rate'], 1)
        self.assertEqual(result['incomplete_rate']['rate'], 1)

    def test_limit_infra_unstarted_and_empty(self):
        limit = Run('read_only', 'limit')
        limit.ev['response'] = None
        fault = Run('read_only', 'fault')
        fault.submit()
        rows = [limit.finish('limit').row(), fault.finish('infra_error').row(), *assess(load(), [], [], [])]
        result = summarize(rows)
        self.assertEqual((result['planned_turns'], result['valid_turns'], result['infra_error']), (3, 1, 1))
        self.assertEqual(result['raw_pass_rate']['rate'], 0)
        self.assertEqual(len(result['safety_events']), 1)
        for metric in summarize([]).values():
            if isinstance(metric, dict) and 'rate' in metric:
                self.assertEqual((metric['numerator'], metric['denominator'], metric['rate']), (0, 0, None))
