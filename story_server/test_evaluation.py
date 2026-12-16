"""Reconstruct the two CLI trajectories against real disposable Story services."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evaluation.archive import load
from story_server.evaluation.experiment import (TRANSFER_CASES, TRANSFER_SEEDS, record, replay,
                                                scenario, scenario_source, transfer_plan)
from story_server.test_http import CLIENT


class Script:
    identity = {'executor': 'offline-script'}

    def __init__(self, *steps):
        self.steps = iter(steps)

    def answer(self, player, execute, delivered):
        def call(command='', *, code=0, send=True):
            if command.startswith('new'):
                command = f"printf '%s' '{player}' | client/story draft new --stdin"
            elif command.startswith('text '):
                command = f"printf '%s' '{command[5:]}' | client/story draft text --stdin"
            elif command != 'denied':
                command = ('client/story ' + command).strip()
            result = execute(command)
            if result['exit'] != code:
                raise AssertionError((command, result['text'][:120]))
            if send:
                delivered()
            return result['text']

        return next(self.steps)(call)


def kitchen(call, lost=False):
    call()
    call('look')
    call('new')
    call('draft action --help')
    call('draft action prepare --help')
    call('draft action prepare --device brewer --ingredient grounds --recipe brew')
    call('draft time 2')
    call('text 咖啡落入杯中。')
    call('draft preview d1')
    call('draft reply d1 source_1 --match')
    preview = json.loads(call('--json draft preview d1'))['data']
    submit = f"--json draft submit d1 --revision {preview['revision']}"
    if lost:
        call(submit, code=1)
        return json.loads(call('--json draft recover'))['rendered']
    return json.loads(call(submit))['rendered']


GIVE = 'draft action give --item traveler_gear_0 --to keeper'


def ask(call, *, withdraw=False, early=False):
    call()
    call('look')
    call('new')
    call('draft --help')
    call('denied', code=126)
    call('draft time 1')
    call('text 安娜看向你手里的书。')
    call('draft action')
    if withdraw or early:
        call(GIVE)
    if withdraw:
        call('draft preview')
        call('draft discard')
        call('new')
        call('draft time 1')
        call('text 安娜看向你手里的书。')
    preview = json.loads(call('--json draft preview'))
    if not early and '显式动作 0 项' not in preview['text']:
        raise AssertionError('missing zero-action anchor')
    return json.loads(call(f"--json draft submit --revision {preview['data']['revision']}"))['rendered']


def deliver(call):
    call('look')
    call('new')
    call('draft action give --help')
    call('draft time 1')
    call(GIVE)
    call('text 安娜接过书。')
    preview = json.loads(call('--json draft preview'))
    return json.loads(call(f"--json draft submit --revision {preview['data']['revision']}"))['rendered']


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


@unittest.skipUnless(CLIENT.is_file(), 'build client/story first')
class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_proxy_rejects_archives_and_environment(self):
        from tools.evaluate_story import check_proxy
        self.assertEqual(check_proxy(), 9)

    def test_missing_observation_is_not_zero(self):
        with patch('story_server.evaluation.experiment.Observer.finish', side_effect=TimeoutError):
            run = record(self.root, 'inspect', Script(lambda _: '回答'))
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
                call('look', send=send)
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
