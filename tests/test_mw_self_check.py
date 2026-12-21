"""The verifier must pass its own models *and* agree with a separate oracle."""
import json

import pytest

from tools import mw_self_check as audit


def test_mw_self_check():
    result = audit.run()
    assert result['workspace'] == {'crates': 10, 'dependencies': 24,
                                   'tools': {'mwc': 'meanwhile-compiler', 'mwc-verify': 'meanwhile-py'}}
    architecture = result['models']['Architecture']
    assert architecture['states'] == 2
    assert set(architecture['reached']) == {'ReaderExists', 'WriterPublishes', 'AuthorizedView', 'NativeVerifier'}
    protocol = result['models']['SearchProtocol']
    assert (protocol['states'], protocol['committed'], protocol['rejected']) == (95, 115, 1346)
    assert set(protocol['reached']) == {
        'InitialFailure', 'DescendantFailure', 'Interrupted', 'MixedCandidates', 'Passed',
    }
    publication = result['models']['Publication']
    assert (publication['states'], publication['committed'], publication['rejected']) == (60, 108, 372)
    assert set(publication['reached']) == {'Concurrent', 'Conflict', 'LateReplay', 'Previewed', 'StalePreview'}
    lifecycle = result['lifecycle']
    assert set(lifecycle['backends']) == {'memory', 'sqlite', 'blobdb'}
    assert set(lifecycle['checks']) == {
        'schedules', 'concurrent_resume', 'continuation_identity_and_retry', 'history_and_forks',
    }
    assert set(lifecycle['replayed_mutations']) == {'NoPreviewReceipt', 'NoConflictReceipt'}
    paired = result['models']['NonInterference']
    assert (paired['states'], paired['committed'], paired['rejected']) == (36, 432, 0)
    assert set(paired['reached']) == {'DifferentTotals', 'EarlierRow', 'MiddleRow', 'LaterRow'}
    visibility = result['visibility']
    assert set(visibility['backends']) == {'memory', 'sqlite', 'blobdb'}
    assert set(visibility['checks']) == {
        'unreadable_scope', 'tagged_nodes_and_edges', 'hidden_components_and_index_fields',
        'restricted_write_is_atomic',
    }
    assert visibility['replayed_mutations'] == {
        'SameTotal': {'action': 'self.visibility.Vary', 'rank': 1},
        'SamePage': {'action': 'self.visibility.Vary', 'rank': 3},
    }
    assert set(result['counterexamples']) == {'NoEarlyClose', 'PublicationBoundary'}
    assert result['compiler_cases'] == {'accepted': 17, 'rejected': 21}
    assert result['scalar_vm'] == {
        'vectors': 84, 'arithmetic': 252, 'short_circuit': 504, 'rollback_rejections': 2,
        'replayed_mutations': {'Arithmetic': 'composite', 'Unpublished': 'remainder'},
        'runtime_errors': ['division by zero', 'remainder by zero', 'i64 arithmetic overflow'],
    }
    assert result['graph_cases'] == {
        'max_states_3': {'PASS': 896, 'FAIL': 1152},
        'max_states_1': {'PASS': 128, 'INCONCLUSIVE': 384},
    }


def test_dependency_drift_cannot_pass_by_only_checking_ranks(monkeypatch):
    # A missing dependency preserves acyclicity but disagrees with Cargo.
    metadata = {'workspace_members': [1, 2], 'packages': [
        {'id': 1, 'name': 'a', 'manifest_path': 'a/Cargo.toml', 'dependencies': [
            {'name': 'b', 'path': 'b', 'kind': None},
        ]},
        {'id': 2, 'name': 'b', 'manifest_path': 'b/Cargo.toml', 'dependencies': []},
    ]}
    body = [{'op': 'create_node', 'bind': name, 'components': {'Crate': {'name': json.dumps(name)}}}
            for name in ['a', 'b']]
    outputs = iter([metadata, {'actions': {'Initialize': {'body': body}}}])
    monkeypatch.setattr(audit.subprocess, 'check_output', lambda *args, **kw: json.dumps(next(outputs)))
    with pytest.raises(ValueError, match='dependency mismatch'):
        audit.check_workspace('mwc')


def test_independent_oracle_rejects_false_pass():
    report = {'model': 'Graph2Case2', 'status': 'PASS', 'bindings': {'Safe': 1}, 'checked': 1}
    # Graph 2 has edge 0 -> 1, with 1 forbidden.
    with pytest.raises(ValueError, match='wrong shortest counterexample'):
        audit.check_graph(report, mask=2, forbidden=1, limit=3)


def test_visibility_requires_a_positive_control():
    # Always returning the public answer satisfies both equality properties.
    # It must not pass if even authorized readers cannot observe a difference.
    source = (audit.MODELS / 'visibility.mw').read_text(encoding='utf-8')
    broken = source.replace('copy:Replica.present and granted', 'false')
    report, = audit.verify(audit.build_mwc(), '-', source=broken)
    assert report['status'] == 'INCONCLUSIVE' and report['complete']
    assert not report['findings'] and not report['reached']
    assert set(report['uncovered']) == {'DifferentTotals', 'EarlierRow', 'MiddleRow', 'LaterRow'}


@pytest.mark.parametrize('suite', ['lifecycle', 'visibility'])
def test_self_check_rejects_empty_native_test_selection(monkeypatch, suite):
    binary = audit.build_mwc()
    original = audit.subprocess.run

    def run(args, **kwargs):
        if args[:2] == ['cargo', 'test']:
            return audit.subprocess.CompletedProcess(args, 0, stdout='running 0 tests\n')
        return original(args, **kwargs)

    monkeypatch.setattr(audit.subprocess, 'run', run)
    with pytest.raises(ValueError, match=f'native {suite} checks missing'):
        getattr(audit, f'check_{suite}')(binary)


def test_compiler_rejection_must_match_expected_diagnostic(monkeypatch):
    def reject(*args, **kwargs):
        return audit.subprocess.CompletedProcess(args, 1, stderr='unrelated error')

    monkeypatch.setattr(audit.subprocess, 'run', reject)
    with pytest.raises(ValueError, match='unrelated error'):
        audit.check_compiler('mwc')


def test_scalar_oracle_catches_floor_division():
    # Inject Python's negative floor division into the reference table only.
    row = audit.scalar_vector(0, -7, 3).replace('quotient: -2,', 'quotient: -3,')
    source = (audit.MODELS / 'scalar.mw').read_text(encoding='utf-8') + '\n' + row
    report, = audit.verify(audit.build_mwc(), '-', '--model', 'ScalarVM', source=source)
    assert report['status'] == 'FAIL' and report['replayed'] and not report['path']
    mismatch, = [row for row in report['findings'] if row['rule_id'] == 'Arithmetic']
    evidence = mismatch['evidence']['v']
    assert (evidence['expected']['v'], evidence['actual']['v']) == (-3, -2)
