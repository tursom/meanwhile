import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import telemetry
from .runner import Runner, clean_env


REF = 'a' * 64
DRAFT = dict(draft_id='d2', revision=4)


def event(seq=0, name='cli.finished', data=None, **fields):
    return dict(schema='aci.event/1', source='cli', run_id='r01', turn_index=1,
                call_index=7, sequence=seq, event=name,
                data={'outcome': 'ok'} if data is None else data, **fields)


def line(*args, **kwargs):
    return (json.dumps(event(*args, **kwargs)) + '\n').encode()


def parse(raw, status=0):
    return telemetry.collect(None if raw is None else io.BytesIO(raw), 'r01', 1, 7, status)


EDIT = line(0, 'draft.edited', dict(field='reply', action_count=0), **DRAFT)


class ContractTests(unittest.TestCase):
    def test_workspace_and_raw(self):
        cases = {
            'draft.created': dict(action_count=0),
            'draft.discarded': dict(action_count=1, action_ids=['a']),
            'preview.completed': dict(action_ids=[], status='awaiting_reply'),
            'submit.started': dict(request_ref=REF),
            'submit.rejected': dict(request_ref=REF),
            'submit.unknown': dict(request_ref=REF),
            'submit.confirmed': dict(request_ref=REF, replayed=False),
            'recover.completed': dict(request_ref=REF, status='cached'),
        }
        for name in ('action.added', 'action.updated', 'action.removed'):
            cases[name] = dict(action_id='a', operation='give', action_count=1)
        for name, data in cases.items():
            with self.subTest(name=name):
                telemetry.validate_event(event(0, name, data, **DRAFT))
                with self.assertRaises(ValueError):
                    telemetry.validate_event(event(0, name, data))
                raw = dict(data, path='raw', operations=['give', 'give'])
                if name.startswith(('submit.', 'preview.', 'recover.')):
                    telemetry.validate_event(event(0, name, raw))
                    with self.assertRaises(ValueError):
                        telemetry.validate_event(event(0, name, dict(raw, operations=[False])))
                with self.assertRaises(ValueError):
                    telemetry.validate_event(event(0, name, raw, **DRAFT))
        for field in ('input', 'text', 'time', 'reply', 'patch'):
            telemetry.validate_event(event(0, 'draft.edited', dict(field=field, action_count=0), **DRAFT))

    def test_unregistered_and_wrong_types(self):
        for changes in [dict(schema='aci.event/2'), dict(offset=0), dict(secret='x'), DRAFT,
                        dict(turn_index=True), dict(call_index=None), dict(sequence=-1),
                        dict(source='runner'), dict(event='unexpected'), dict(data=[]),
                        dict(data=dict(outcome='error')), dict(data=dict(outcome='ok', error_code='X')),
                        dict(data=dict(outcome='ok', ticket='secret'))]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                telemetry.validate_event({**event(), **changes})
        for changes in [dict(draft_id=''), dict(revision=0), dict(revision=True),
                        dict(data=dict(request_ref=REF.upper(), replayed=False)),
                        dict(data=dict(request_ref=REF, replayed=0)),
                        dict(data=dict(request_ref='request-id', replayed=False))]:
            with self.assertRaises(ValueError):
                base = event(0, 'submit.confirmed', dict(request_ref=REF, replayed=True), **DRAFT)
                telemetry.validate_event({**base, **changes})

    def test_missing_and_truncated(self):
        for raw in (None, b''):
            self.assertEqual([w for w, _ in parse(raw).warnings], ['telemetry.missing'])
        for raw, count in [(EDIT, 1), (EDIT.rstrip(), 1), (EDIT + b'{"secret":', 1),
                           (line().rstrip(), 1), (b'\xf0', 0)]:
            shard = parse(raw)
            self.assertEqual(len(shard.events), count)
            self.assertEqual([w for w, _ in shard.warnings], ['telemetry.truncated'])

    def test_bad_middle_keeps_valid_lines(self):
        for bad in (b'\xff\n', b'\xef\xbb\xbf' + line(), b'[]\n', b'\n', line().rstrip() + b'\r\n',
                    b'x' * (3 * telemetry.MAX_LINE) + b'\n',
                    line().replace(b'"ok"', b'"ok", "outcome":"ok"'),
                    line().replace(b'"sequence": 0', b'"sequence": NaN'),
                    line().replace(b'"sequence": 0', b'"sequence": 1e999'),
                    line().replace(b'r01', b'r02'), line(offset=42),
                    line(data=dict(outcome='ok', ticket='PRIVATE'))):
            with self.subTest(prefix=bad[:12]):
                shard = parse(EDIT + bad + line(1))
                self.assertEqual([e['sequence'] for e in shard.events], [0, 1])
                self.assertEqual([w for w, _ in shard.warnings], ['telemetry.invalid'])
                self.assertEqual(shard.warnings[0][1]['line'], 2)
                self.assertNotIn('PRIVATE', repr(shard))

    def test_replay_conflict_gap_and_terminal(self):
        self.assertFalse(parse(EDIT * 2 + line(1)).warnings)
        self.assertEqual(len(parse(EDIT * 2 + line(1)).events), 2)
        for raw, reason in [(EDIT + EDIT.replace(b'reply', b'patch') + line(1), 'sequence_conflict'),
                            (EDIT + line(2), 'sequence_gap'), (line() + line(1), 'after_finished')]:
            self.assertEqual([d['reason'] for _, d in parse(raw).warnings], [reason])
        self.assertEqual(parse(line(), 1).warnings[0][1]['reason'], 'exit_mismatch')
        failure = line(data=dict(outcome='error', error_code='CLI_ERROR'))
        self.assertFalse(parse(failure, 1).warnings)
        self.assertTrue(parse(failure, 0).warnings)
        self.assertTrue(parse(failure, -9).warnings)

    def test_bound_diagnostics_but_keep_parsing(self):
        shard = parse(b'\n' * 1000 + line())
        self.assertEqual(len(shard.warnings), telemetry.MAX_INVALID)
        self.assertEqual(shard.events, [event()])
        self.assertEqual(parse(line() + b'{').warnings,
                         [('telemetry.invalid', {'reason': 'after_finished', 'line': 2})])


# A real subprocess that speaks only the wire protocol, with no fixture or service.
CLI = r'''
import json, os, sys, time
env = os.environ
base = dict(schema='aci.event/1', source='cli', run_id=env['STORY_EVAL_RUN_ID'],
            turn_index=int(env['STORY_EVAL_TURN']), call_index=int(env['STORY_EVAL_CALL']))
assert 'STORY_EVAL_STALE' not in env and 'UNRELATED_PARENT' not in env
assert ('STORY_EVAL_FD' in env) != ('STORY_EVAL_TRACE' in env)
if 'STORY_EVAL_FD' in env:
    fd = int(env['STORY_EVAL_FD'])
    assert fd >= 3 and not os.get_blocking(fd)
    os.set_blocking(fd, True)  # Stress the collector with a lossless producer.
else:
    path = env['STORY_EVAL_TRACE']
    assert os.path.isabs(path) and not os.path.lexists(path)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
def send(seq=0, name='cli.finished', data=None, **fields):
    row = dict(base, event=name, sequence=seq, data=data or {'outcome':'ok'}, **fields)
    os.write(fd, (json.dumps(row) + '\n').encode())
'''


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(self.enterContext(TemporaryDirectory()))
        self.env = dict(STORY_EVAL_RUN_ID='stale', STORY_EVAL_FD='2', STORY_EVAL_STALE='secret',
                        STORY_EVAL_TRACE=str(self.cwd / 'stale'), STORY_TOKEN='token-secret')
        self.runner = Runner('run-1', Path(sys.executable), self.cwd, self.env)
        self.events = self.runner.events

    def invoke(self, script, turn=0, **kwargs):
        return self.runner.invoke(turn, ['-B', '-c', CLI + script], **kwargs)

    def names(self):
        return [e['event'] for e in self.events]

    def test_isolated_calls_delivery_and_reset(self):
        r = self.runner
        self.assertEqual(clean_env(self.env), {'STORY_TOKEN': 'token-secret'})
        self.assertIn('STORY_EVAL_STALE', self.env)
        with patch.dict(os.environ, UNRELATED_PARENT='secret'):
            p = self.invoke("send(); print(sys.stdin.read(), end=''); sys.stderr.write('err')",
                            stdin='private\n字🙂')
        self.assertIsInstance(p, subprocess.CompletedProcess)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, 'private\n字🙂', 'err'))
        self.assertEqual(self.names(), ['cli.invoked', 'cli.finished', 'cli.returned'])
        self.assertEqual(self.events[0]['data']['stdin_chars'], len(p.stdout))
        self.assertEqual(self.events[-1]['data']['stdout_chars'], len(p.stdout))
        self.assertEqual(self.events[-1]['data']['stderr_chars'], 3)
        for secret in ('private', 'secret', 'send()', 'STORY_TOKEN', str(self.cwd)):
            self.assertNotIn(secret, repr(self.events))
        self.assertFalse((self.cwd / 'stale').exists())
        r.emit('session.reset', dict(session_index=1, phase='after_preview'), turn_index=0)
        self.invoke('send()', public_argv=['preview'])
        self.assertEqual(self.events[-3]['data']['argv'], ['preview'])
        r.delivered(0, 12)
        self.assertEqual(self.events[-1]['event'], 'tool.delivered')
        self.assertEqual((self.events[-1]['call_index'], self.events[-1]['sequence']), (1, 2))
        with self.assertRaises(ValueError):
            r.delivered(0, 12)
        self.invoke('send()', turn=1)
        self.assertEqual(self.events[-1]['call_index'], 0)
        self.assertEqual([e['offset'] for e in self.events], list(range(len(self.events))))
        self.assertTrue(r.complete(0) and r.complete(1))
        for row in self.events:
            telemetry.validate_event(row, merged=True)

    def test_emit_scopes_and_no_mutable_aliases(self):
        r = self.runner
        r.emit('run.started', dict(planned_turns=1))
        r.emit('turn.started', dict(session_index=0), turn_index=0)
        obs = dict(phase='before', observation_ref='o1', complete=True, commits=[])
        row = r.emit('state.observed', obs, source='observer', turn_index=0)
        self.assertEqual(row['sequence'], 0)
        obs['commits'].append(dict(request_ref=REF, commit_ref='c1'))
        self.assertEqual(self.events[-1]['data']['commits'], [])
        for bad in (dict(obs, complete=False), dict(obs, commits=[{'commit_ref': 'x'}]),
                    dict(obs, commits=None), dict(obs, complete=1)):
            with self.assertRaises(ValueError):
                r.emit('state.observed', bad, source='observer', turn_index=0)
        r.emit('state.observed', dict(obs, phase='after'), source='observer', turn_index=0)
        r.emit('tool.denied', dict(error_code='DENIED'), turn_index=0)
        r.emit('turn.finished', dict(status='limit', commits=1, evidence_ref=None,
                                     trace_complete=True), turn_index=0)
        r.emit('run.finished', dict(finished_turns=1))
        self.assertEqual([e['sequence'] for e in self.events], [0, 0, 0, 1, 1, 2, 1])
        self.assertTrue(r.complete(0))

    def test_rejected_before_launch(self):
        for run in ('', 'r x', 'r\n', 'a' * 65, '档'):
            with self.assertRaises(ValueError):
                Runner(run, Path(sys.executable), self.cwd, {})
        for arg in ('--url', '-url=http://example.invalid', '--token', 'STORY_EVAL_FD=1'):
            with self.assertRaises(ValueError):
                self.runner.invoke(0, [arg])
        for name, data in [('turn.started', {'session_index': True}), ('cli.finished', {'outcome': 'ok'}),
                           ('tool.denied', {'error_code': 'secret text'}), ('run.started', {'planned_turns': 1}),
                           ('tool.delivered', {'chars': 1})]:
            with self.assertRaises(ValueError):
                self.runner.emit(name, data, turn_index=0)
        self.assertFalse(self.events)

    def test_errors_and_missing_shard(self):
        self.invoke("send(data={'outcome':'error','error_code':'DRAFT_BUSY'}); sys.exit(1)")
        self.assertTrue(self.runner.complete(0))
        self.assertEqual(self.events[-1]['data']['error_code'], 'DRAFT_BUSY')
        self.invoke("sys.stderr.write('private'); sys.exit(2)")
        self.assertEqual(self.names()[-3:], ['cli.invoked', 'telemetry.missing', 'cli.returned'])
        self.assertEqual(self.events[-1]['data']['error_code'], 'CLI_ERROR')
        self.invoke('send()')
        self.assertFalse(self.runner.complete(0))
        self.assertNotIn('private', repr(self.events))

    def test_no_shard_expected_without_process(self):
        runner = Runner('failed', self.cwd / 'missing', self.cwd, {})
        result = runner.invoke(0, [])
        self.assertEqual(result.returncode, 125)
        self.assertEqual([e['event'] for e in runner.events], ['cli.invoked', 'cli.returned'])
        self.assertEqual(runner.events[-1]['data']['error_code'], 'IO_ERROR')
        self.assertFalse(runner.complete(0))

    @patch('evaluation.runner._Capture', side_effect=OSError)
    def test_capture_failure_does_not_prevent_launch(self, _):
        p = self.runner.invoke(0, ['-B', '-c', 'import os; print(any(k.startswith("STORY_EVAL_") for k in os.environ))'])
        self.assertEqual((p.returncode, p.stdout), (0, 'False\n'))
        self.assertEqual(self.events[-2]['event'], 'telemetry.missing')
        self.assertFalse(self.runner.complete(0))

    def test_timeout_preserves_prefix_and_output(self):
        p = self.invoke("""
send(0, 'draft.created', {'action_count':0}, draft_id='d1', revision=1)
os.write(fd, b'{"secret":')
print('answer', flush=True)
time.sleep(30)
""", timeout=0.5)
        self.assertEqual((p.returncode, p.stdout), (124, 'answer\n'))
        self.assertEqual(self.names(), ['cli.invoked', 'draft.created', 'telemetry.truncated', 'cli.returned'])
        self.assertEqual(self.events[-1]['data']['error_code'], 'TIMEOUT')
        self.assertNotIn('secret', repr(self.events))
        self.assertFalse(self.runner.complete(0))

    @unittest.skipUnless(os.name == 'posix', 'pass_fds requires POSIX')
    def test_drain_large_streams_and_isolate_descriptors(self):
        with (self.cwd / 'unrelated').open('wb') as other:
            os.set_inheritable(other.fileno(), True)
            p = self.invoke(f'''
assert fd != {other.fileno()}
try: os.fstat({other.fileno()})
except OSError: pass
else: raise AssertionError('unexpected fd')
sys.stdout.write('x' * 200000)
sys.stderr.write('y' * 200000)
for i in range(1500):
    send(i, 'draft.created', {{'action_count':0}}, draft_id='d1', revision=i+1)
send(1500)
assert len(sys.stdin.read()) == 200000
''', stdin='z'*200000, timeout=5)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(len(self.events), 1503)
        self.assertTrue(self.runner.complete(0))

    def test_limit_does_not_break_business_output(self):
        with patch.object(telemetry, 'MAX_TRACE', 1024):
            p = self.invoke("send(); os.write(fd, b'x' * 300000); print('done')", timeout=5)
        self.assertEqual((p.returncode, p.stdout), (0, 'done\n'))
        self.assertEqual(self.events[-2]['data']['reason'], 'trace_limit')
        self.assertFalse(self.runner.complete(0))

    @patch('evaluation.runner._USE_FD', False)
    def test_private_file_fallback(self):
        paths = [self.invoke('send(); print(path)').stdout.strip() for _ in range(2)]
        self.assertNotEqual(*paths)
        self.assertFalse(any(Path(p).exists() for p in paths))
        self.assertTrue(self.runner.complete(0))
        self.runner.invoke(1, ['-B', '-c', 'pass'])
        self.assertEqual(self.events[-2]['event'], 'telemetry.missing')
        if os.name == 'posix':
            self.invoke("os.close(fd); os.unlink(path); os.symlink('/dev/null', path)")
            self.assertEqual(self.events[-2]['data']['reason'], 'unavailable')


if __name__ == '__main__':
    unittest.main()
