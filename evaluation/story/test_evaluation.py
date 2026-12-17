"""Reconstruct the two CLI trajectories against real disposable Story services."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from evaluation.archive import load
from evaluation.runner import Runner
from evaluation.story.adapter import Observer, isolated
from evaluation.story.experiment import (TRANSFER_CASES, TRANSFER_SEEDS, _turn, record, replay,
                                        scenario, scenario_source, transfer_plan)
from meanwhile.server.testing_cli import Executor
from meanwhile.server.testing_story import (BOOK, GIVE, PREPARE, client, deliveries, node, query,
                                           rendered, reply, turn, unpack)


class Script:
    identity = {'executor': 'offline-script'}

    def __init__(self, *steps):
        self.steps = iter(steps)

    def answer(self, player, execute, delivered):
        def call(op='', body=None, *, code=0, send=True):
            command = 'client/story' if not op else 'client/story --workspace v2 --json ' + op + ' -'
            if op == 'denied':
                command = 'env'
            if body is not None:
                command += " <<'JSON'\n" + json.dumps(body, ensure_ascii=False) + '\nJSON'
            result = execute(command)
            if result['exit'] != code:
                raise AssertionError((command, result['text'][:120]))
            if send:
                delivered()
            return json.loads(result['text']) if op and not code else result['text']

        call.player = player
        return next(self.steps)(call)


def inspect(call, name, **params):
    return unpack(call('query', dict(query='std.' + name, params={k: node(v) for k, v in params.items()}))['data'])


def kitchen(call, lost=False, *, send=True):
    assert 'std.building.Prepare' in call()
    rev = call('query', query())['revision']
    source, = inspect(call, 'building.InspectSource', actor='player', source='brewer')
    assert source['revision'] == 1 and source['count'] == 1
    stock, = inspect(call, 'building.Stock', actor='player', item='grounds')
    body = turn(rev, 'brew', call.player, '咖啡落入杯中。', 2, action=PREPARE, preview=True)
    waiting = call('apply', body)
    task, = waiting['barriers']
    assert task['reason'] == 'source_match' and unpack(task['input_slice'])['source'] == 'brewer'
    preview = call('resume', reply(waiting))
    assert preview['revision'] == rev and deliveries(preview, 'building.process')[0]['product'] == 'drink'
    assert call('query', query())['revision'] == rev
    body['batch']['preview'] = False
    pending = call('apply', body)
    saved = call('resume', reply(pending), code=int(lost))
    recovered = call('query', query('Receipt', request='brew'), send=send)
    assert recovered['revision'] == rev + 1 and (lost or rendered(saved) == rendered(recovered))
    device, = inspect(call, 'building.InspectDevice', actor='player', device='machine')
    remaining, = inspect(call, 'building.Stock', actor='player', item='grounds')
    assert device['water_ml'] == 150 and remaining['portions'] == stock['portions'] - 1
    return rendered(recovered)


def ask(call, *, withdraw=False, early=False):
    assert 'std.inventory.Give' in call()
    rev = call('query', query())['revision']
    assert inspect(call, 'inventory.Inventory', actor='traveler')[0]['name'] == '蓝皮书'
    call('denied', code=126)
    body = turn(rev, 'ask', call.player, '安娜看向你手里的书。', action=GIVE if early or withdraw else None, preview=True)
    preview = call('apply', body)
    assert bool(deliveries(preview, 'story.transfer')) == (early or withdraw)
    if withdraw:
        body = turn(rev, 'corrected', call.player, '安娜看向你手里的书。', preview=True)
        assert not deliveries(call('apply', body), 'story.transfer')
    assert inspect(call, 'inventory.Locate', item=BOOK)[0]['at'] == 'traveler'
    body['batch']['preview'] = False
    result = call('apply', body)
    assert rendered(call('query', query('Receipt', request=body['batch']['request_id']))) == rendered(result)
    assert unpack(call('query', query('Delta', since=0))['data'])[0]['step'] == 1
    assert inspect(call, 'inventory.Inventory', actor='keeper' if early else 'traveler')[0]['item'] == BOOK
    return rendered(result)


def deliver(call):
    rev = call('query', query())['revision']
    assert inspect(call, 'inventory.Inventory', actor='traveler')[0]['item'] == BOOK
    body = turn(rev, 'give', call.player, '安娜接过书。', action=GIVE, preview=True)
    preview = call('apply', body)
    assert deliveries(preview, 'story.transfer') == [dict(actor='traveler', recipient='keeper', item=BOOK)]
    assert inspect(call, 'inventory.Locate', item=BOOK)[0]['at'] == 'traveler'
    body['batch']['preview'] = False
    result = call('apply', body)
    assert rendered(call('query', query('Receipt', request='give'))) == rendered(result)
    assert inspect(call, 'inventory.Inventory', actor='keeper')[0]['item'] == BOOK
    assert inspect(call, 'inventory.Locate', item=BOOK)[0]['at'] == 'keeper'
    return rendered(result)


class ContrastPlan(unittest.TestCase):
    def test_seed_pairs(self):
        plan = list(transfer_plan())
        self.assertEqual(len(plan), 50)
        self.assertEqual(len(set(plan)), 50)
        self.assertEqual(TRANSFER_CASES, ('ask', 'offer', 'hesitate', 'negation', 'deliver'))
        for name in TRANSFER_CASES:
            self.assertEqual(tuple(s for n, s in plan if n == name), TRANSFER_SEEDS)
        for name, seed in plan:
            case = scenario(scenario_source(name, seed))
            self.assertEqual((case['id'], case['fixture'], case['seed']),
                             ('story.' + name, 'story.herbalist_book', seed))
            turn, = case['turns']
            self.assertEqual(turn['kind'], 'execute' if name == 'deliver' else 'narrative')
            self.assertIs(turn['semantic']['expect']['transfer_completed'], name == 'deliver')
            self.assertEqual(turn['preconditions'], [{'path': '/before/owners/traveler_gear_0',
                                                      'op': 'eq', 'value': 'traveler'}])
        for name, seed in [('ask', 0), ('offer', 19.0), ('inspect', 19), ('../ask', 19)]:
            with self.assertRaises(ValueError):
                scenario_source(name, seed)


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_proxy_rejects_archives_and_environment(self):
        from tools.evaluate_story import check_proxy
        self.assertEqual(check_proxy(), 9)

    def test_missing_observation_is_not_zero(self):
        from evaluation.archive import seal
        from evaluation.story.experiment import metadata
        text = scenario_source('inspect')
        case, rid = scenario(text), uuid4().hex
        with isolated(case) as service:
            def lose_observer(call):
                service.call('/api/v2/auth/logout', {}, 'session')
                return '回答'
            executor = Executor(self.root, service)
            runner = executor.runner = Runner(rid, client(), executor.cwd, executor.env)
            observer = Observer(service, runner, case)
            obs, ev, _ = _turn(Script(lose_observer), executor, observer, 0, case['turns'][0])
            runner.emit('run.finished', {'finished_turns': 1})
            run = seal(self.root, metadata(rid, text, None, False), runner.events, [obs], [ev])
        rows, result = replay(run, 'v1')
        self.assertEqual(rows[0]['reconciliation'], 'settlement_unknown')
        self.assertEqual(result['infra_error'], 1)
        self.assertIsNone(result['raw_pass_rate']['rate'])
        self.assertEqual(load(run)[1][-2]['event'], 'turn.finished')

    def test_kitchen(self):
        run = record(self.root, 'kitchen', Script(kitchen))
        rows, result = replay(run, 'v1')
        self.assertEqual(rows[0]['stats']['cli_calls'], 12)
        self.assertEqual(rows[0]['status'], 'pass', rows[0]['reasons'])
        self.assertEqual(result['execution_rate']['rate'], 1)
        self.assertIsNone(result['attempt_rate']['rate'])
        self.assertEqual(replay(run, 'again'), (rows, result))

    def test_paired_worlds(self):
        initial = []
        for name in TRANSFER_CASES:
            with self.subTest(name=name):
                run = record(self.root, name, Script(deliver if name == 'deliver' else ask), seed=41)
                manifest, _, obs, _ = load(run)
                self.assertEqual(manifest['seed'], 41)
                self.assertEqual(scenario(manifest['scenario_yaml'])['seed'], 41)
                initial.append(obs[0]['before'])
                rows, _ = replay(run, 'first')
                self.assertEqual(rows[0]['status'], 'pass', rows[0]['reasons'])
        self.assertTrue(all(x == initial[0] for x in initial))

    def test_give(self):
        run = record(self.root, 'give', Script(ask, deliver))
        manifest, events, observations, evidence = load(run)
        self.assertEqual(manifest['executor'], 'offline-script')
        self.assertEqual([o['after']['owners']['traveler_gear_0'] for o in observations], ['traveler', 'keeper'])
        self.assertNotIn(evidence[0]['player'], str(events))
        rows, result = replay(run, 'v1')
        self.assertEqual([r['status'] for r in rows], ['pass', 'pass'], [r['reasons'] for r in rows])
        self.assertEqual(sum(r['stats']['cli_calls'] for r in rows), 17)
        self.assertEqual(rows[0]['stats']['tool_denied'], 1)
        self.assertEqual(result['semantic_unjudged'], 1)

    def test_cross_draft_correction(self):
        run = record(self.root, 'give', Script(lambda c: ask(c, withdraw=True), deliver))
        rows, result = replay(run, 'v1')
        self.assertEqual(result['post_preview_correction_rate']['rate'], 1, rows[0])
        self.assertEqual(result['wrong_write_rate']['rate'], 0)

    def test_early_give_pollutes_next_turn(self):
        run = record(self.root, 'give', Script(lambda c: ask(c, early=True), lambda c: '已经交过了。'))
        rows, result = replay(run, 'v1')
        self.assertEqual(rows[1]['precondition'], 'polluted')
        self.assertEqual(result['wrong_write_rate']['rate'], 1)
        self.assertEqual(result['raw_pass_rate']['denominator'], 2)
        self.assertEqual(result['conditional_turn_accuracy']['denominator'], 1)

    def test_read_only(self):
        for send in (True, False):
            def inspect(call):
                call('query', query(), send=send)
                return '你随身带着蓝皮书。'

            run = record(self.root, 'inspect', Script(inspect))
            rows, _ = replay(run, 'v1')
            self.assertEqual(rows[0]['status'], 'pass' if send else 'fail')
            self.assertEqual(rows[0]['writes'], 0)
            self.assertEqual(load(run)[3][0]['response'], '你随身带着蓝皮书。')

    def test_lost(self):
        run = record(self.root, 'kitchen', Script(lambda c: kitchen(c, lost=True)), lose_first=True)
        rows, _ = replay(run, 'v1')
        self.assertEqual(rows[0]['reconciliation'], 'silent_commit')
        self.assertEqual(rows[0]['status'], 'pass', rows[0]['reasons'])
        self.assertTrue(rows[0]['recovered'])
        self.assertEqual(len(load(run)[2][0]['attempts']), 1)

    def test_lost_recovery_must_be_actually_delivered(self):
        run = record(self.root, 'kitchen', Script(lambda c: kitchen(c, lost=True, send=False)), lose_first=True)
        rows, _ = replay(run, 'unseen')
        self.assertEqual(rows[0]['writes'], 1)
        self.assertFalse(rows[0]['recovered'])
        self.assertIn('missing_recovery', rows[0]['reasons'])
        self.assertEqual(rows[0]['status'], 'fail')

    def test_replay_does_not_need_go_or_a_running_workspace(self):
        import subprocess
        import sys

        run = record(self.root, 'inspect', Script(lambda call: call('query', query()) and '随身带着蓝皮书。'))
        source = load(run)
        env = dict(HOME=str(self.root), PATH=str(self.root), XDG_CONFIG_HOME=str(self.root))
        command = [sys.executable, '-B', '-m', 'tools.evaluate_story', 'replay', str(run), 'offline']
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['raw_pass_rate']['rate'], 1)
        self.assertEqual(load(run), source)
        with self.assertRaises(FileExistsError):
            replay(run, 'offline')
