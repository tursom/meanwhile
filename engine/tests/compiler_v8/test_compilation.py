"""V8-01..06: compile independent YAML inputs, then verify and exercise their actual plans."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest

from compiler_v8 import VerifierError, canonical, errors, schema, verify
from compiler_v8.checker import Bindings
from compiler_v8.expressions import evaluate
from compiler_v8.lowering import compile_story, prepare
from . import reference


DATA = Path(__file__).with_name('fixtures')
PACKAGES = {'redstone': ['human', 'cognition', 'mine'], 'storage': ['machine'], 'reports': ['organization']}
LEVELS = frozenset({'contextual', 'isolated'})


def fixture(name):
    story = schema.load_assembly((DATA / f'{name}.yaml').read_bytes())
    packages = [schema.load_package((DATA / f'{pkg}.yaml').read_bytes()) for pkg in PACKAGES[name]]
    return story, packages


def bindings(story, levels=LEVELS):
    # Fixture-only preapproval of the declared channels; production must use the host's actual mounts.
    generations = {r['id']: i + 1 for key in ('world_scopes', 'entities')
                   for i, r in enumerate(story.get(key, []))}
    grants = {}
    for wire in story.get('wiring', []):
        for endpoint in wire['to_entity_slots']:
            key = (wire['from_scope'], endpoint, wire['channel'], wire['out_policy'], wire['valid_while_edge'])
            i = len(grants)
            grants[key] = (dict(id=f'out{i}', holder='sender', action='PROJECT_OUT', revision=1),
                           dict(id=f'in{i}', holder='receiver', action='INGEST', revision=1))
    return Bindings(generations, grants, levels)


def approve(ir):
    # Test double for a host that reviewed this particular artifact.
    meta, artifact = ir['meta_topology'], ir['artifact_digest']
    return SimpleNamespace(lockfile=deepcopy(ir['lockfile']), scopes=deepcopy(meta['scopes']),
        grants={g['id']: artifact for g in meta['grants']},
        contracts={t['contract_ref']: dict(execution=t['execution'], artifact_digest=artifact)
                   for bp in ir['scope_blueprints'].values() for t in bp['semantic_tasks']},
        limits=dict(max_hops=4, max_depth=3, max_nodes=64, max_visited_nodes=64, max_bytes=8192,
                    max_output_tokens=1024, max_steps=32, max_unpacked_bytes=32768))


def compile_fixture(story, packages, levels=LEVELS):
    host = bindings(story, levels)
    candidate = prepare(story, packages, bindings=host)
    canonical.canonical_bytes(candidate.report)
    verified = compile_story(story, reversed(packages), bindings=host, trust_context=approve(candidate.ir))
    assert candidate.ir == verified
    return verified, candidate.report


class CompilationTest(unittest.TestCase):
    def test_redstone(self):
        story, packages = fixture('redstone')
        self.assertEqual(set(story['entities'][0]), {'id', 'preset'})
        self.assertEqual(set(story['entities'][1]), {'id', 'preset', 'overrides', 'initial_priors'})
        ir, report = compile_fixture(story, packages)
        self.assertEqual(len(ir['meta_topology']['grants']), 4)
        self.assertEqual(len(ir['meta_topology']['routes']), 2)
        mick = report['instances']['mick']
        blueprints = ir['scope_blueprints']
        bp = blueprints[mick['blueprint']]
        other = blueprints[report['instances']['miner_generic']['blueprint']]
        self.assertEqual(other['semantic_tasks'], [])
        self.assertEqual(other['initial'], [])
        self.assertEqual(len(bp['initial']), 4)
        self.assertEqual([t['execution'] for t in bp['semantic_tasks']], ['isolated', 'isolated'])
        fields = mick['slots']
        arb, proj = bp['arbitrations'][0], bp['projections'][0]
        def sample(score, surprise):
            frame = {fields['salience']: score, fields['sensory_surprise']: surprise, fields['posture']: 1}
            return reference.single_focus(arb, proj, 100, 82, [frame])
        low = sample(28, 15)
        self.assertEqual((low['free'], low['samples'][0]['score']), (6, 43))
        self.assertNotIn(fields['posture'], low['samples'][0]['fields'])
        high = sample(88, 85)
        self.assertEqual((high['held'], high['focus']['score'], high['focus']['cost']), (25, 100, 75))
        retention = bp['metrics'][2]['expr_ast']
        base, last, stability = 100, 0, 8
        for tick, want in [(120, 85), (360, 80), (855, 70), (856, 69), (1095, 55), (1496, 29), (1960, 0)]:
            value = evaluate(retention, {fields['base']: base, fields['last_strengthened']: last,
                             fields['stability']: stability, mick['metrics']['sleep_cycles']: tick})
            self.assertEqual(value, want)
            if tick in (120, 360):
                base, last, stability = min(100, value + 20), tick, stability + 4

    def test_storage(self):
        ir, _ = compile_fixture(*fixture('storage'), levels=frozenset())
        bp = ir['scope_blueprints']['b0']
        self.assertEqual(reference.share(bp['metrics'][0]['initial'], [2, 1]), [7, 3])
        active = False
        for value, want in [(90, False), (91, True), (75, True), (74, False)]:
            active = reference.latch(bp['rules'][0]['trigger'], active, value)
            self.assertEqual(active, want)
        graph = dict(scope=dict(id='s0', gen=1), type_version=1, anchors={}, dedup={}, boundary=[],
                     nodes=[dict(id='sample', gen=3, type='point', attrs={'n': 42})], edges=[])
        pack, restore = bp['transforms']
        self.assertEqual(reference.unpack(restore, reference.pack(pack, graph)), graph)

    def test_reports(self):
        ir, report = compile_fixture(*fixture('reports'))
        instance = report['instances']['hq']
        bp, f = ir['scope_blueprints'][instance['blueprint']], instance['slots']
        self.assertEqual(len(ir['meta_topology']['routes']), 2)
        self.assertEqual([t['execution'] for t in bp['semantic_tasks']], ['isolated', 'contextual'])
        def frame(clearance, priority):
            return {f['clearance']: clearance, f['priority']: priority, f['classified_source']: 123}
        projection = bp['projections'][0]
        reports = [(projection, item, 'l0') for item in [frame(3, 100), frame(2, 85)]]
        result = reference.multi_slot(bp['arbitrations'][0], 1, [], reports)
        self.assertEqual(result['accepted'][0]['fields'], {f['priority']: 85})
        claims = [dict(id=k, source='src', target=k, evidence=k, valid_span=dict(metric='m0', start=1, end=2))
                  for k in ['a', 'b']]
        merged = reference.coexist_conflict(bp['transforms'][0], claims)
        self.assertEqual(merged['assertions'], claims)
        self.assertEqual(len(merged['conflicts']), 1)

    def test_interpolation_is_explicit_and_cannot_overwrite_samples(self):
        story, packages = fixture('storage')
        story['entities'][0]['preset'] = 'cognition.machine.with_estimates'
        ir, report = compile_fixture(story, packages)
        bp = ir['scope_blueprints']['b0']
        names = report['instances']['unit']
        task = bp['semantic_tasks'][0]
        self.assertEqual(task['execution'], 'isolated')
        self.assertEqual(task['writes'], [names['slots']['estimates']])
        self.assertEqual(task['audit_tags_allowed'], [names['types']['interpolated']])
        self.assertEqual(bp['rules'][0]['trigger'], {'kind': 'explicit'})
        task['reducer']['append_to'] = names['slots']['samples']
        ir['ir_digest'] = canonical.ir_digest(ir)
        ir['artifact_digest'] = canonical.artifact_digest(ir)
        # Even a freshly approved digest must not bypass structural validation.
        with self.assertRaises(VerifierError) as cm:
            verify(ir, approve(ir))
        self.assertEqual(cm.exception.code, errors.E_CAPABILITY_UNGRANTED)
        self.assertTrue(cm.exception.path.endswith('/reducer'))

    def test_alpha_equivalence(self):
        for story_name, renames in [('redstone', [('cognition.human', 'example.alpha'),
                ('sleep_cycles', 'counter_b'), ('memory_retention', 'value_a'), ('IdentifiedAs', 'relation_c')]),
                ('storage', [('cognition.machine', 'example.beta'), ('storage_usage', 'pressure')]),
                ('reports', [('organization.intelligence', 'example.gamma'), ('Contradicts', 'edge_k')])]:
            with self.subTest(story=story_name):
                story, packages = fixture(story_name)
                orig, _ = compile_fixture(story, packages)
                text = canonical.canonical_bytes([story, packages]).decode()
                for old, new in renames:
                    text = text.replace(old, new)
                renamed, _ = compile_fixture(*canonical.loads(text))
                self.assertEqual(orig['scope_blueprints'], renamed['scope_blueprints'])
                self.assertEqual(orig['ir_digest'], renamed['ir_digest'])
                self.assertNotEqual(orig['artifact_digest'], renamed['artifact_digest'])

    def test_default_override_and_plan_change(self):
        story, packages = fixture('redstone')
        orig, _ = compile_fixture(story, packages)
        params = story['entities'][1]['overrides']
        params.clear()
        self.assertEqual(compile_fixture(story, packages)[0]['ir_digest'], orig['ir_digest'])
        params['capture_threshold'] = 66
        self.assertNotEqual(compile_fixture(story, packages)[0]['ir_digest'], orig['ir_digest'])

    def test_unapproved_source(self):
        story, packages = fixture('redstone')
        host = bindings(story)
        for change in ('missing', 'downgrade', 'unwired', 'cycle', 'version'):
            with self.subTest(change=change):
                a, p = deepcopy((story, packages))
                h, expected = host, errors.E_CAPABILITY_UNGRANTED
                if change == 'missing':
                    h = Bindings(host.generations, {}, LEVELS)
                elif change == 'downgrade':
                    h = bindings(story, frozenset({'contextual'}))
                    expected = errors.E_ILLEGAL_ISOLATION_DOWNGRADE
                elif change == 'unwired':
                    a['wiring'][0]['to_entity_slots'].pop()
                elif change == 'cycle':
                    p[1]['imports'] = [a['imports'][1]]
                    expected = errors.E_CYCLIC_DEPENDENCY
                else:
                    a['imports'][1]['version'] = '5.0.0'
                    expected = errors.E_AMBIGUOUS_SYMBOL
                with self.assertRaises(VerifierError) as cm:
                    prepare(a, p, bindings=h)
                self.assertEqual(cm.exception.code, expected)

    def test_replay_after_permission_change(self):
        ir, _ = compile_fixture(*fixture('reports'))
        trusted = approve(ir)
        trusted.grants.clear()
        with self.assertRaises(VerifierError) as cm:
            verify(ir, trusted)
        self.assertEqual(cm.exception.code, errors.E_CAPABILITY_UNGRANTED)

    def test_story_identity_is_not_plan_identity(self):
        story, packages = fixture('storage')
        original, _ = compile_fixture(story, packages)
        story['story']['id'] = 'different_owner'
        other, _ = compile_fixture(story, packages)
        self.assertEqual(original['ir_digest'], other['ir_digest'])
        self.assertNotEqual(original['artifact_digest'], other['artifact_digest'])
        with self.assertRaises(VerifierError) as cm:
            verify(other, approve(original))
        self.assertEqual(cm.exception.code, errors.E_INTEGRITY)

    def test_explicit_preset_equivalence(self):
        story, packages = fixture('redstone')
        baseline, _ = compile_fixture(story, packages)
        presets = packages[0]['presets']
        flat = deepcopy(presets['background_npc'])
        flat['attach_transforms'].append('rebuild')
        flat['attach_tasks'] = ['encode_episode', 'reconstruct']
        presets['full_agent_npc'] = flat
        alternative, _ = compile_fixture(story, packages)
        self.assertEqual(baseline['ir_digest'], alternative['ir_digest'])

    def test_fallback_is_resolved_before_runtime(self):
        story, packages = fixture('redstone')
        # Keep just the optional explicit action in this variant.
        story['entities'][1]['overrides'].pop('encoding_surprise')
        packages[0]['presets']['full_agent_npc']['add_tasks'] = ['reconstruct']
        ir, report = compile_fixture(story, packages, levels=frozenset())
        mick = report['instances']['mick']
        bp = ir['scope_blueprints'][mick['blueprint']]
        self.assertEqual(mick['fallback'], {'reconstruct': 'reinforce_gist_only'})
        self.assertFalse(bp['semantic_tasks'])
        self.assertFalse(any(t['op'] == 'Expand' for t in bp['transforms']))
        self.assertEqual(bp['rules'][-1]['effects'], [{'transform': mick['transforms']['gist']}])

    def test_task_reads_include_integrator_dependencies(self):
        story, packages = fixture('reports')
        domain = packages[0]
        local = deepcopy(domain['projections'][0])
        local.update(id='local', eligibility_expr='threat_exposure >= 0')
        domain['projections'].append(local)
        domain['presets']['classified_vault']['attach_projections'] = ['local']
        domain['semantic_tasks'][0]['projection'] = 'local'
        ir, report = compile_fixture(story, packages)
        hq = report['instances']['hq']
        task = ir['scope_blueprints'][hq['blueprint']]['semantic_tasks'][0]
        for key in ('alert_level', 'fiscal_quarters', 'threat_exposure'):
            self.assertIn(hq['metrics'][key], task['reads'])
