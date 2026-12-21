"""Check MW against Cargo, compiler/VM oracles, native transaction schedules and graph distances."""

import json
import subprocess
import sys
from collections import Counter
from itertools import batched, product
from math import inf
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'native/v2/Cargo.toml'
EXAMPLES = ROOT / 'docs/v2/examples'
MODELS = EXAMPLES / 'verification/self'
EXIT = {'PASS': 0, 'FAIL': 1, 'INCONCLUSIVE': 2}


def require(condition, message):
    # These checks must still run with python -O.
    if not condition:
        raise ValueError(message)


def build_mwc():
    output = subprocess.check_output([
        'cargo', 'build', '--quiet', '--locked', '--manifest-path', MANIFEST,
        '--bin', 'mwc', '--bin', 'mwc-verify', '--message-format=json-render-diagnostics',
    ], cwd=ROOT, text=True)
    for artifact in map(json.loads, output.splitlines()):
        if artifact.get('executable') and artifact['target']['name'] == 'mwc':
            return artifact['executable']
    raise ValueError('Cargo did not produce mwc')


def verify(binary, *args, source=None):
    proc = subprocess.run([binary, 'verify', *args], input=source, cwd=ROOT,
                          encoding='utf-8', stdout=subprocess.PIPE, timeout=60)
    result = json.loads(proc.stdout)
    models = result['models']
    require(models, f'no model results: {result}')
    statuses = {m['status'] for m in models}
    require(statuses <= EXIT.keys(), f'unknown model status: {statuses}')
    expected = next(status for status in ('FAIL', 'INCONCLUSIVE', 'PASS') if status in statuses)
    require(result['status'] == expected and proc.returncode == EXIT[expected],
            f'inconsistent aggregate result: {result}')
    return models


def check_workspace(binary):
    # Compare every declared internal normal dependency, including isolated crates.
    # Read MW's actual initialization statements, not a regex over the source.
    workspace = json.loads(subprocess.check_output([
        'cargo', 'metadata', '--locked', '--no-deps', '--format-version', '1',
        '--manifest-path', MANIFEST,
    ], cwd=ROOT))
    packages = {p['name']: p for p in workspace['packages'] if p['id'] in workspace['workspace_members']}
    members = {Path(p['manifest_path']).parent: p['name'] for p in packages.values()}
    edges = {(name, members[Path(dep['path'])]) for name, p in packages.items() for dep in p['dependencies']
             if dep['kind'] is None and dep.get('path') and Path(dep['path']) in members}
    doc = json.loads(subprocess.check_output([binary, 'export', MODELS / 'architecture.mw'], cwd=ROOT))
    body = doc['actions']['Initialize']['body']
    crates = {s['bind']: json.loads(s['components']['Crate']['name']) for s in body if s['op'] == 'create_node'}
    declared = [(crates[s['from']], crates[s['to']]) for s in body
                if s['op'] == 'create_edge' and 'DependsOn' in s['components']]
    require(Counter(crates.values()) == Counter(packages.keys()),
            f'workspace mismatch: declared={sorted(crates.values())}, actual={sorted(packages)}')
    require(Counter(declared) == Counter(edges),
            f'dependency mismatch: missing={edges - set(declared)}, extra={Counter(declared) - Counter(edges)}')
    tools = [(json.loads(s['components']['Tool']['binary']), crates[s['bind']])
             for s in body if 'Tool' in s['components']]
    targets = [(t['name'], p['name']) for p in packages.values() for t in p['targets']
               if 'bin' in t['kind'] and t['name'] in ('mwc', 'mwc-verify')]
    require(Counter(tools) == Counter(targets) and len(targets) == 2,
            f'authoring target mismatch: declared={tools}, actual={targets}')
    return {'crates': len(crates), 'dependencies': len(edges), 'tools': dict(tools)}


def check_models(binary):
    results = {}
    for name, file, dependency in [('Architecture', 'architecture.mw', 'runtime.mw'),
                                   ('SearchProtocol', 'search.mw', 'verifier.mw'),
                                   ('Publication', 'lifecycle.mw', None),
                                   ('NonInterference', 'visibility.mw', None)]:
        args = ['--dep', EXAMPLES / dependency] if dependency else []
        report, = verify(binary, MODELS / file, *args)
        require(report['model'] == name and report['status'] == 'PASS' and report['complete']
                and report['states'] == report['checked'] > 0 and report['reached']
                and not report['uncovered'] and not report['empty_bindings'] and not report['findings'],
                f'{name}: {report}')
        results[name] = {k: report[k] for k in ('states', 'committed', 'rejected', 'reached')}
    return results


def check_lifecycle(binary):
    # Check the specification first. The native slice then compares it with
    # real apply/resume requests in a second store at each schedule prefix.
    source = (MODELS / 'lifecycle.mw').read_text(encoding='utf-8')
    condition = 'not stale and not request:Request.preview'
    require(source.count(condition) == 1, 'publication mutation target changed')
    witnesses = {}
    for replacement, rule, actions in [
        ('not stale', 'NoPreviewReceipt', ['Begin', 'Resolve']),
        ('not request:Request.preview', 'NoConflictReceipt', ['Begin', 'Begin', 'Resolve', 'Resolve']),
    ]:
        bad, = verify(binary, '-', source=source.replace(condition, replacement))
        require(bad['status'] == 'FAIL' and bad['replayed'] and rule in {f['rule_id'] for f in bad['findings']}
                and [cmd['action'] for _, cmd in bad['path']] == ['self.lifecycle.' + a for a in actions],
                f'expected {rule} witness: {bad}')
        witnesses[rule] = actions

    checks = ('schedules', 'concurrent_resume', 'continuation_identity_and_retry', 'history_and_forks')
    return check_native('lifecycle', checks, witnesses)


def check_visibility(binary):
    # Change only the model, never the runtime's access-control implementation.
    source = (MODELS / 'visibility.mw').read_text(encoding='utf-8')
    witnesses = {}
    for before, after, rule, rank in [
        ('includePrivate(copy, granted) => copy:Replica.privateRank',
         'copy:Replica.present => copy:Replica.privateRank', 'SameTotal', 1),
        ('includePrivate(copy, granted) and copy:Replica.privateRank < 4',
         'copy:Replica.present and copy:Replica.privateRank == 3', 'SamePage', 3),
    ]:
        require(source.count(before) == 1, f'{rule}: mutation target changed')
        bad, = verify(binary, '-', source=source.replace(before, after))
        require(bad['status'] == 'FAIL' and bad['replayed'] and len(bad['path']) == 1
                and {f['rule_id'] for f in bad['findings']} == {rule}, f'missing {rule} witness: {bad}')
        _, step = bad['path'][0]
        pairs = [(f['bindings']['a']['v']['id']['id'], f['bindings']['b']['v']['id']['id'])
                 for f in bad['findings']]
        require(step['action'] == 'self.visibility.Vary' and step['args']['present']['v'] is True
                and step['args']['rank']['v'] == rank and sorted(pairs) == [('left', 'right'), ('right', 'left')],
                f'{rule}: unexpected counterexample: {bad}')
        witnesses[rule] = {'action': step['action'], 'rank': rank}
    checks = ('unreadable_scope', 'tagged_nodes_and_edges', 'hidden_components_and_index_fields',
              'restricted_write_is_atomic')
    return check_native('visibility', checks, witnesses)


def check_native(suite, checks, witnesses):
    # Real grants, barriers and branch commands are outside the verifier's
    # action subset. Never accept a successful but empty native test filter.
    backends = ('memory', 'sqlite', 'blobdb')
    names = [f'{backend}::{suite}::{check}' for backend, check in product(backends, checks)]
    proc = subprocess.run([
        'cargo', 'test', '--locked', '--quiet', '--manifest-path', MANIFEST,
        '-p', 'meanwhile-runtime', '--test', 'slice', '--', '--exact', *names,
        '--format', 'pretty', '--color', 'never', '--test-threads=1',
    ], cwd=ROOT, stdout=subprocess.PIPE, encoding='utf-8')
    lines = set(proc.stdout.splitlines())
    missing = [name for name in names if f'test {name} ... ok' not in lines]
    require(proc.returncode == 0 and not missing, f'native {suite} checks missing or failed: {missing}\n{proc.stdout}')
    return {'backends': list(backends), 'checks': list(checks), 'replayed_mutations': witnesses}


def check_mutations(binary):
    # Remove just the completion check, then inject an illicit second publisher.
    # Mutate temporary sources only. An error parsing a mutant is not a counterexample.
    results = {}
    with TemporaryDirectory() as folder:
        for model, dep, before, after, rule, actions in [
            ('search.mw', 'verifier.mw', ' and current:Expansion.remaining == 0', '',
             'NoEarlyClose', ['demo.verifier.Initialize', 'demo.verifier.Accept', 'demo.verifier.Close']),
            ('architecture.mw', 'runtime.mw', 'edge viewPlan from query to packs',
             'edge leak from query to store { Uses { operation: .commit } Publishes {} }\nedge viewPlan from query to packs',
             'PublicationBoundary', ['demo.runtime.Initialize']),
        ]:
            text = (EXAMPLES / dep).read_text(encoding='utf-8')
            require(text.count(before) == 1, f'{dep}: mutation target changed')
            mutant = Path(folder) / dep
            mutant.write_text(text.replace(before, after), encoding='utf-8')
            report, = verify(binary, MODELS / model, '--dep', mutant)
            require(report['status'] == 'FAIL' and report['replayed']
                    and {row['rule_id'] for row in report['findings']} == {rule}
                    and [cmd['action'] for _, cmd in report['path']] == actions,
                    f'{rule}: expected replayed counterexample, got {report}')
            results[rule] = actions
    return results


def check_compiler(binary):
    """Check both acceptance and the reason for rejection, without running a world."""
    counts = Counter()

    def check(body, error=None):
        source = 'pack self.compiler @1\n' + body
        proc = subprocess.run([binary, 'check', '-'], input=source, cwd=ROOT,
                              encoding='utf-8', capture_output=True, timeout=30)
        if error is None:
            require(proc.returncode == 0, f'valid program rejected: {source}\n{proc.stderr}')
            counts['accepted'] += 1
        else:
            require(proc.returncode == 1 and error in proc.stderr,
                    f'expected {error!r}: {source}\nexit={proc.returncode}, {proc.stderr}')
            counts['rejected'] += 1

    # All subsets of the three declared members, with and without a default.
    # An open enum can always gain a new member, even when all three are listed.
    members = ('quotient', 'remainder', 'composite')
    for opened, wildcard, mask in product((False, True), (False, True), range(8)):
        arms = [f'.{name} => {i}' for i, name in enumerate(members) if mask & (1 << i)]
        if wildcard:
            arms.append('_ => -1')
        expected = None
        if not arms:
            expected = 'match requires arms'
        elif not wildcard and (opened or len(arms) != len(members)):
            expected = 'non-exhaustive match'
        check(('open ' if opened else '') + 'enum Operation { ' + ', '.join(members) + ' }\n'
              'view Code(op: Operation) { project { code: match op { ' + ', '.join(arms) + ' } } }', expected)

    for body, error in [
        ('view Bad(n: int) { project { code: match n { 1 => 0, 1 => 2, _ => 3 } } }', 'duplicate match pattern'),
        ('enum A { x } enum B { x } view Bad(a: A) { project { same: a == B.x } }', 'incompatible equality'),
        ('action Bad() requires write { guard 1 }', 'expected Bool, got Int'),
        ('fn identity(x: int) -> int { return x } view Bad() { project { n: identity(false) } }', 'expected Int, got Bool'),
        ('component Data on node { n: int } view Bad(p: node) { project { n: p:Data.absent } }', 'undeclared field absent'),
        ('view Bad() { project { n: unknown(0) } }', 'unknown local function'),
    ]:
        check(body, error)
    return dict(counts)


def scalar_vector(index, x, y):
    # Python // rounds down. MW integer division truncates toward zero.
    # For y=0 the *model* returns a sentinel without evaluating / or %.
    quotient = abs(x) // abs(y) if y else 0
    if (x < 0) != (y < 0):
        quotient = -quotient
    remainder = x - quotient * y if y else 0
    composite = (y + 1) * x - 3 * y + 6
    return (f'node input{index} {{ Vector {{ x: {x}, y: {y}, quotient: {quotient}, '
            f'remainder: {remainder}, composite: {composite} }} }}\n')


def check_scalar_mutations(binary, fixture):
    # Removing parentheses must change the arithmetic result. Swapping which
    # commands are accepted preserves aggregate counts but publishes a denied write.
    results = {}
    for model, before, after, rule, operation, accepted in [
        ('ScalarVM', '(y - 2)', 'y - 2', 'Arithmetic', 'composite', True),
        ('RejectedWrite', 'check event.accept', 'check not event.accept', 'Unpublished', 'remainder', False),
    ]:
        require(fixture.count(before) == 1, f'{model}: mutation target changed')
        report, = verify(binary, '-', '--model', model, source=fixture.replace(before, after))
        require(report['status'] == 'FAIL' and report['replayed'] and len(report['path']) == 1
                and {row['rule_id'] for row in report['findings']} == {rule},
                f'{model}: expected replayed {rule} counterexample, got {report}')
        _, step = report['path'][0]
        require(step['action'] == 'self.scalar.Select' and step['args']['op']['v'] == operation
                and step['args']['accept']['v'] is accepted, f'{model}: unexpected witness {step}')
        results[rule] = operation
    return results


def check_scalars(binary):
    fixture = (MODELS / 'scalar.mw').read_text(encoding='utf-8')
    values = (-7, -3, -2, -1, 0, 1, 2, 3, 7)
    vectors = [scalar_vector(i, x, y) for i, (x, y) in enumerate(product(values, repeat=2))]
    source = fixture + '\n' + ''.join(vectors)
    normal, denied = verify(binary, '-', source=source)
    samples = len(vectors) + 3  # Three hand-written vectors in the standalone model.
    require(normal['model'] == 'ScalarVM' and normal['status'] == 'PASS' and normal['complete']
            and normal['states'] == normal['checked'] == 3 and normal['committed'] == normal['rejected'] == 9
            and set(normal['reached']) == {'Quotient', 'Remainder', 'Composite'}
            and all(normal['bindings'][rule] == samples * 3 for rule in ('Arithmetic', 'ShortOr', 'ShortAnd')),
            f'scalar evaluation mismatch: {normal}')
    require(denied['model'] == 'RejectedWrite' and denied['status'] == 'PASS' and denied['complete']
            and denied['states'] == denied['checked'] == 1 and denied['committed'] == 0 and denied['rejected'] == 2
            and denied['bindings'] == {'Unpublished': 1}, f'rejected write was not isolated: {denied}')

    # Force execution of error paths. They must not become findings or guard rejections.
    faults = [('x / y', 'division by zero'), ('x % y', 'remainder by zero'),
              ('9223372036854775807 + x', 'i64 arithmetic overflow')]
    for expr, reason in faults:
        broken = fixture.replace('y == 0 => 0', f'y == 0 => {expr}', 1)
        report, = verify(binary, '-', '--model', 'ScalarVM', source=broken)
        require(report['status'] == 'INCONCLUSIVE' and reason in report['reason']
                and not report['complete'] and not report['findings'] and not report['rejected'],
                f'expected {reason}: {report}')
    return {'vectors': samples, 'arithmetic': normal['bindings']['Arithmetic'],
            'short_circuit': normal['bindings']['ShortOr'] + normal['bindings']['ShortAnd'],
            'rollback_rejections': denied['rejected'], 'replayed_mutations': check_scalar_mutations(binary, fixture),
            'runtime_errors': [reason for _, reason in faults]}


def graph_model(mask, forbidden):
    arcs = [i for i in range(9) if mask & (1 << i)] or [-1]
    return f'''\nverify Graph{mask}Case{forbidden + 1} {{
        domain Arcs = {arcs}
        domain Points = nodes has Cursor
        explore Follow {{ cursor: Points arc: Arcs }}
        invariant Safe(p: Points): p:Cursor.pos != {forbidden}
    }}\n'''


def check_graph(report, mask, forbidden, limit):
    # Floyd-Warshall, independent of the native BFS, its queue and state keys.
    nodes = range(3)
    edges = {(i, j) for i, j in product(nodes, repeat=2) if mask & (1 << (3 * i + j))}
    distance = {(i, j): 0 if i == j else 1 if (i, j) in edges else inf for i, j in product(nodes, repeat=2)}
    for k, i, j in product(nodes, repeat=3):
        distance[i, j] = min(distance[i, j], distance[i, k] + distance[k, j])
    reachable = {i for i in nodes if distance[0, i] < inf}
    name = f'Graph{mask}Case{forbidden + 1}'
    require(report['model'] == name, f'expected {name}, got {report["model"]}')
    require(report['bindings'] == {'Safe': report['checked']}, f'{name}: skipped a property binding')
    if forbidden in reachable:
        cursor = {'t': 'ref', 'v': {'scope': 'visible', 'origin': 'persistent',
                                    'id': {'kind': 'node', 'id': 'cursorRoot'}}}
        require(report['status'] == 'FAIL' and report['replayed'] and not report['complete']
                and report['findings'] == [{'rule_id': 'Safe', 'bindings': {'p': cursor}}]
                and len(report['path']) == distance[0, forbidden], f'{name}: wrong shortest counterexample: {report}')
        pos = 0
        for permission, command in report['path']:
            src, dst = divmod(command['args']['arc']['v'], 3)
            require(permission == 'write' and command['scope'] == 'visible' and command['args']['cursor'] == cursor
                    and command['action'] == 'self.graph.Follow' and src == pos and (src, dst) in edges,
                    f'{name}: illegal step {command}')
            pos = dst
        require(pos == forbidden, f'{name}: wrong witness {pos}')
    elif len(reachable) > limit:
        require(report['status'] == 'INCONCLUSIVE' and not report['complete'] and report['states'] == limit
                and report['reason'] == 'state budget exhausted', f'{name}: budget error: {report}')
    else:
        require(report['status'] == 'PASS' and report['complete'] and not report['findings']
                and report['states'] == report['checked'] == len(reachable)
                and report['committed'] == sum(i in reachable for i, _ in edges)
                and report['committed'] + report['rejected'] == len(reachable) * max(len(edges), 1),
                f'{name}: incomplete exploration: {report}')


def check_graphs(binary):
    fixture = (MODELS / 'graph.mw').read_text(encoding='utf-8')
    results = {}
    for budget, forbidden in [(3, [-1, 0, 1, 2]), (1, [-1])]:
        counts = Counter()
        # Batching only amortizes process startup. CLI models must remain isolated.
        for cases in batched(product(range(512), forbidden), 32):
            source = fixture + ''.join(graph_model(*case) for case in cases)
            reports = verify(binary, '-', '--max-states', str(budget), source=source)
            for report, case in zip(reports, cases, strict=True):
                check_graph(report, *case, budget)
                counts[report['status']] += 1
        results[f'max_states_{budget}'] = dict(counts)
    return results


def run():
    binary = build_mwc()
    return {'status': 'PASS', 'workspace': check_workspace(binary), 'models': check_models(binary),
            'compiler_cases': check_compiler(binary), 'scalar_vm': check_scalars(binary),
            'lifecycle': check_lifecycle(binary), 'visibility': check_visibility(binary),
            'counterexamples': check_mutations(binary), 'graph_cases': check_graphs(binary)}


if __name__ == '__main__':
    try:
        print(json.dumps(run(), indent=2))
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'MW self-check failed: {error}')
