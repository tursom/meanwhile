"""Exercise the two locked native binaries together, never an installed older mwc."""
import json
import subprocess
from pathlib import Path

import pytest

from tools.mw_self_check import build_mwc

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / 'docs/v2/examples/verification'


@pytest.fixture(scope='module')
def mwc():
    binary = build_mwc()

    def run(command, *args, source=None, code=0):
        files = ['-'] if source is not None else []
        result = subprocess.run([binary, command, *files, *args], input=source,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == code, result.stderr + result.stdout
        if command == 'verify':
            report = json.loads(result.stdout)
            assert report['status'] == ['PASS', 'FAIL', 'INCONCLUSIVE'][code]
            return report
        return result.stderr if code else result.stdout
    return run


def test_cross_pack_transfer_and_mutant(mwc, tmp_path):
    checks = EXAMPLES / 'trade_verify.mw'
    business = EXAMPLES / 'trade.mw'
    mwc('check', checks, '--dep', business)
    report, = mwc('verify', checks, '--dep', business)['models']
    assert report['complete'] and report['checked'] == report['states'] == 5
    assert report['candidates'] == {'demo.trade.Transfer': 100}
    assert (report['committed'], report['rejected']) == (14, 86)
    assert report['bindings'] == {'Conservation': 5, 'NonNegative': 10, 'EmptyWallet': 10}
    assert report['reached'] == ['EmptyWallet']
    fault = tmp_path / 'trade.mw'
    fault.write_text(business.read_text().replace('+ amount', '+ amount + 1'))
    bad, = mwc('verify', checks, '--dep', fault, code=1)['models']
    assert bad['replayed'] and not bad['complete']
    assert bad['findings'] == [{'rule_id': 'Conservation', 'bindings': {}}]
    step, = bad['path']
    assert step[1]['action'] == 'demo.trade.Transfer'
    assert step[1]['args']['amount']['v'] == 1


def test_business_export_and_summary_ignore_private_views(mwc):
    source = (EXAMPLES / 'duel.mw').read_text()
    plain = source.split('verify Duel')[0]
    for command, args in [('export', []), ('check', ['--summary'])]:
        public = json.loads(mwc(command, *args, source=source))
        assert public == json.loads(mwc(command, *args, source=plain))
        assert '__mw_verify' not in str(public)
    duel, = mwc('verify', source=source)['models']
    assert duel['states'] == 12 and duel['bindings']['SingleTurn'] == 48
    assert duel['reached'] == ['Knockout']


def test_withdrawal_matches_legacy_counts_and_checks_available_balance(mwc, tmp_path):
    model = EXAMPLES / 'withdrawal_verify.mw'
    checks = EXAMPLES.parent / 'withdrawal_checks.mw'
    package = EXAMPLES.parent / 'withdrawal.mw'
    inputs = [model, '--dep', checks, '--dep', package]
    baseline, = mwc('verify', *inputs)['models']
    assert (baseline['states'], baseline['committed'], baseline['rejected']) == (19, 21, 111)
    assert len(baseline['reached']) == 5 and baseline['bindings']['WalletTotal'] == 19
    assert baseline['candidates']['demo.withdrawal.SubmitWithdrawal'] == 2
    for name, ids in [('residual_fee', {'WrongHold', 'WalletTotal'}),
                      ('incorrect_attempt_amount', {'InvalidProof'})]:
        mutant = EXAMPLES / 'mutations' / f'{name}.mw'
        failed, = mwc('verify', *inputs, '--dep', mutant, code=1)['models']
        assert failed['replayed'] and {row['rule_id'] for row in failed['findings']} == ids
        assert all(row['evidence']['v']['reason']['v'] for row in failed['findings'])
    faulty = tmp_path / 'extra_debit.mw'
    faulty.write_text('''pack demo.fault @1
        use demo.withdrawal @1
        on demo.withdrawal::PaymentConfirmed {
            let wallet = event.order:demo.withdrawal::Withdrawal.account
            set wallet:demo.withdrawal::Wallet.availableCents = wallet:demo.withdrawal::Wallet.availableCents - 1
        }''')
    failed, = mwc('verify', *inputs, '--dep', faulty, code=1)['models']
    assert failed['replayed'] and failed['findings'][0]['rule_id'] == 'Conservation'


COUNTER = '''pack demo.counter @1
component Counter on node { n: int }
node root { Counter { n: 0 } }
action Tick(item: node) requires write {
    guard item:Counter.n < 3
    set item:Counter.n = item:Counter.n + 1
}
verify Count {
    domain Items = nodes has Counter
    explore Tick { item: Items }
    invariant Bounded(item: Items): item:Counter.n <= 3
    cover Done(item: Items): item:Counter.n == 3
}
'''


def test_action_match_verifies_reachable_branches_and_preflights_every_arm(mwc):
    source = COUNTER.replace('set item:Counter.n = item:Counter.n + 1', '''match item:Counter.n {
        0 | 1 => { set item:Counter.n = item:Counter.n + 1 },
        2 => { set item:Counter.n = 3 },
        _ => {},
    }''')
    report, = mwc('verify', source=source)['models']
    assert report['states'] == 4 and report['reached'] == ['Done']
    unsupported = source.replace('_ => {}', '_ => { let roll = random(1, 6) }')
    report, = mwc('verify', source=unsupported, code=2)['models']
    assert 'Random' in report['reason'] and report['states'] == 0


def test_multiple_models_and_path_replay(mwc):
    source = COUNTER + '''verify TooStrict {
        domain I = nodes has Counter
        explore Tick { item: I }
        invariant Limit(item: I): item:Counter.n < 2
    }'''
    first, second = mwc('verify', source=source, code=1)['models']
    assert first['status'] == 'PASS' and first['checked'] == 4
    assert second['model'] == 'TooStrict' and second['replayed'] and len(second['path']) == 2
    assert second['findings'][0]['bindings']['item']['v']['id']['id'] == 'root'
    assert mwc('verify', '--model', 'Count', source=source)['models'] == [first]
    assert 'unknown' in mwc('verify', '--model', 'Unknown', source=source, code=2)['reason']
    initial, = mwc('verify', source=COUNTER.replace('<= 3', '> 0'), code=1)['models']
    assert initial['replayed'] and not initial['path'] and initial['checked'] == 1


def test_package_member_and_private_views(mwc, tmp_path):
    (tmp_path / 'pack.toml').write_text('[package]\nname = "demo.counter"\nversion = 1\n')
    business, model = COUNTER.split('verify Count')
    (tmp_path / 'business.mw').write_text(business.split('\n', 1)[1])
    member = tmp_path / 'checks.mw'
    member.write_text('verify Count' + model)
    assert '__mw_verify' not in mwc('check', member, '--summary')
    report, = mwc('verify', tmp_path)['models']
    assert report['checked'] == 4
    member.write_text('verify Count' + model.replace('Tick', 'Absent'))
    assert 'checks.mw' in mwc('check', tmp_path, code=1)


@pytest.mark.parametrize('option', ['--max-states', '--max-transitions', '--max-bindings'])
def test_budgets_are_not_success(mwc, option):
    report, = mwc('verify', option, '1', source=COUNTER, code=2)['models']
    assert 'budget' in report['reason'] and not report['complete']


def test_empty_binding_and_uncovered_goals(mwc):
    empty = COUNTER.replace('node root { Counter { n: 0 } }', '')
    report, = mwc('verify', source=empty, code=2)['models']
    assert report['complete'] and report['empty_bindings'] == ['Bounded', 'Done']
    assert report['candidates'] == {'demo.counter.Tick': 0}
    report, = mwc('verify', source=COUNTER.replace('== 3', '== 4'), code=2)['models']
    assert report['complete'] and report['uncovered'] == ['Done']


@pytest.mark.parametrize(('old', 'new', 'message'), [
    ('explore Tick { item: Items }', 'domain Numbers = [1] explore Tick { item: Numbers }', 'incompatible'),
    ('nodes has Counter', 'nodes has Missing', 'Missing'),
    ('explore Tick', 'domain Missing = fresh [1] explore Tick', 'fresh'),
    ('explore Tick', 'domain Duplicate = [1, 1] explore Tick', 'duplicate'),
    ('explore Tick', 'invariant Diagnostic { expect empty Missing() } explore Tick', 'Missing'),
    ('explore Tick', 'explore Unknown', 'Unknown'),
    ('item: Items }', 'other: Items }', 'expected parameters'),
    ('item:Counter.n <= 3', 'item:Counter.n', 'Bool'),
    ('item:Counter.n <= 3', 'item:Counter.missing == 0', 'missing'),
])
def test_preflight_before_search(mwc, old, new, message):
    source = COUNTER.replace(old, new)
    assert message in mwc('check', source=source, code=1)
    report = mwc('verify', source=source, code=2)
    assert message in report['reason'] and report['models'] == []


def test_nullary_and_unsupported_reaction(mwc):
    source = '''pack demo.callbacks @1
        event Changed()
        action Tick() requires write { emit Changed {} }
        on Changed { check true }
        verify Once { explore Tick {} invariant Valid: true cover Reach: true }
    '''
    report, = mwc('verify', source=source)['models']
    assert report['checked'] == report['committed'] == 1
    report, = mwc('verify', source=source.replace('check true', 'let n = random(1, 2)'), code=2)['models']
    assert 'Random' in report['reason'] and not report['complete']


def test_same_edge_id_and_fields_with_opposite_endpoints_are_distinct_states(mwc):
    source = '''pack demo.routes @1
        component Marker on node {}
        component Link on edge indexed {}
        node alice { Marker {} }
        node bob { Marker {} }
        action Connect(a: node, b: node) requires write {
            guard a != b
            edge route from a to b { Link {} }
        }
        verify Routes {
            domain Players = nodes has Marker
            explore Connect { a: Players b: Players }
            invariant Valid: true
        }'''
    result, = mwc('verify', source=source)['models']
    assert result['states'] == 3 and result['committed'] == 2


def test_unused_dependency_cannot_supply_action_or_component(mwc, tmp_path):
    dependency = tmp_path / 'other.mw'
    dependency.write_text('pack demo.other @1 component Other on node {} action Skip() requires write {}')
    for source in (COUNTER.replace('nodes has Counter', 'nodes has demo.other::Other'),
                   COUNTER.replace('explore Tick { item: Items }', 'explore demo.other::Skip {}')):
        result = mwc('verify', '--dep', dependency, source=source, code=2)
        assert 'unresolved reference' in result['reason']
