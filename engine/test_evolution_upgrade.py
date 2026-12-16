"""A32: actual timeline and catalog compiler, only temporary native saves and fixture manifests."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import unittest
from unittest.mock import patch

import archive
from domains import evolution_upgrade as upgrade
from native_db import temporary
import resource_catalog
import setting
import state
import story
import timeline
from test_cli_fixtures import offline_environment
from test_evolution import pulse, wait
from test_package_fixtures import resource


def data(manifests, name):
    return next(r['data'] for r in manifests['chime']['resources'] if r['id'] == 'chime.' + name)


def job(kind, name, **params):
    draft = pulse(kind, **params)
    draft['actions'][0]['id'] = name
    return draft


def fuel(snapshot):
    return snapshot['evolution']['graph']['nodes']['lamp']['properties']['fuel']


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        self.old = {name: resource_catalog.parse_manifest(
            (resource_catalog.ROOT / name / 'package.yaml').read_text(encoding='utf8'))
            for name in ('narrative', 'chime')}
        self.new = deepcopy(self.old)
        self.new['chime']['version'] = '1.1.0'
        data(self.new, 'Burn')['evolution']['rate'] = -2
        self.db = temporary()
        self.addCleanup(self.db.close)
        timeline.schema(self.db)
        self.args = self.db, 'fixture', 'main', 'upgrade'

    def start(self, edit=None):
        with setting.use_manifests(self.old):
            initial = state.initial(story_id='chime', seed=42)
        if edit:
            edit(initial['evolution'])
        timeline.start(self.db, initial)
        self.db.commit()

    def play(self, draft, branch='main'):
        with self.db:
            node = timeline.play(self.db, draft, branch=branch)
        return timeline.load(self.db, node)

    def test_paused_job_and_in_flight_bridge(self):
        self.start()
        self.play(wait(100, simulation={'schedule': [dict(task_id='later', due_time=103,
                  event=dict(event_id='later', event_type='later'))]}))
        self.play(pulse('Sleep', who='body'))
        self.play(job('Repair', 'fix'))
        self.play(pulse(ticks=4))
        self.play(job('Pause', 'pause', job='fix'))
        self.play(pulse('Walk', 1, to='node:tower'))
        before = self.play(pulse('Ring', 1))
        sent = before['turn']['evolution_report']['events'][0]['id']
        self.assertEqual(fuel(before), 9)
        parent = timeline.position(self.db, 'main')
        checkout = timeline.active(self.db)
        saved = list(timeline.iter_nodes(self.db))
        with setting.use_manifests(self.new):
            info = self.db.info()
            with self.db:
                self.db.begin()
                plan = upgrade.preview(*self.args)
                for _ in range(9):
                    self.assertEqual(upgrade.preview(*self.args), plan)
            self.assertEqual(self.db.info(), info)
            self.assertEqual(plan['activities'], 1)
            self.assertEqual(plan['clocks'], {'chime.Real': 100, 'chime.Dream': 6})
            applied = upgrade.apply(*self.args, plan['digest'])
            self.assertFalse(self.db.in_transaction)
            with self.assertRaises(ValueError):
                upgrade.apply(*self.args, plan['digest'])
        node = applied.pop('node')
        self.assertEqual(applied, plan)
        self.assertEqual(timeline.position(self.db, 'main'), parent)
        self.assertEqual(timeline.active(self.db), checkout)
        self.assertEqual(timeline.position(self.db, 'upgrade')[1], node)
        self.assertEqual(timeline.parent(self.db, node), parent[1])
        self.assertEqual(list(timeline.iter_nodes(self.db))[:-1], saved)
        migrated = timeline.load(self.db, node)
        expected = deepcopy(before)
        expected['step'] += 1
        expected['turn'] = migrated['turn']
        expected['evolution']['programs']['chime.Burn']['evolution']['rate'] = -2
        with setting.use_manifests(self.new):
            expected['resources']['catalog'].update(setting.load_catalog(['chime']))
        self.assertEqual(migrated, expected)
        self.assertEqual(migrated['turn']['minutes'], 0)
        self.assertIn(plan['digest'], migrated['turn']['narration'])

        # No new catalog in scope: both continuations must run their own pinned plans.
        for branch, remaining in [('upgrade', 5), ('main', 7)]:
            with self.subTest(branch=branch):
                self.play(job('Resume', 'resume', job='fix'), branch)
                tide = self.play(pulse(ticks=12), branch)
                self.assertEqual(fuel(tide), remaining)
                self.play(pulse('Stay'), branch)
                done = self.play(pulse(ticks=4), branch)
                self.assertEqual([(e['type'], e['paid']) for e in done['turn']['evolution_report']['events']
                                  if e['type'] == 'chime.Repaired'], [('chime.Repaired', 10)])
                retry = self.play(job('Repair', 'fix'), branch)
                tool = retry['evolution']['jobs']['resources']['chime.Tools']
                self.assertEqual((tool['activities'], tool['materials']), ({}, 10))
                self.play(pulse('Wake'), branch)
                heard = self.play(wait(10), branch)
                event, = heard['turn']['evolution_report']['events']
                self.assertEqual((event['at'], event['parent']), (102, sent))
                self.play(pulse('Listen', who='body'), branch)
                later = self.play(wait(5), branch)
                self.assertEqual([m['type'] for m in later['evolution']['inbox']['body']],
                                 ['chime.Chime', 'chime.Knock'])
                head = timeline.position(self.db, branch)[1]
                self.assertIsNotNone(timeline.reader(self.db, head).get('causal/events/later'))

    def test_rebind_only_and_dynamic_guard(self):
        for name, n in [('Light', 1), ('Heavy', 3)]:
            self.old['chime']['resources'].append(resource('chime.' + name, 'core.GraphProgram',
                data=dict(ir='story.graph/1', select={'lamp': 'chime.Lamp'}, derive={'chime.Weight': n})))
        world = data(self.old, 'World')
        world['bindings'] = {'chime.Weight': 'chime.Light'}
        world['domains']['actions']['chime.Lift'] = dict(facet='sleeper',
            guard=dict(node='lamp', field='chime.Weight', maximum=2))
        self.start()
        self.play(pulse('Sleep', who='body'))
        new = deepcopy(self.old)
        new['chime']['version'] = '1.0.1'
        data(new, 'World')['bindings']['chime.Weight'] = 'chime.Heavy'
        bad = deepcopy(new)
        data(bad, 'Heavy')['derive']['chime.Weight'] = True
        with setting.use_manifests(bad), self.assertRaises(ValueError):
            upgrade.preview(*self.args)
        with setting.use_manifests(new):
            plan = upgrade.preview(*self.args)
            self.assertIn('chime.World', plan['changes']['bindings'])
            upgrade.apply(*self.args, plan['digest'])
        self.play(pulse('Lift'))
        with self.assertRaises(ValueError):
            self.play(pulse('Lift'), 'upgrade')

    def test_derived_change_on_explicit_noncurrent_branch(self):
        for manifests in (self.old, self.new):
            data(manifests, 'Burn')['evolution']['rate'] = -1
            data(manifests, 'World')['bindings'] = {'chime.Level': 'chime.Gauge'}
            manifests['chime']['resources'].append(resource('chime.Gauge', 'core.GraphProgram',
                data=dict(ir='story.graph/1', select={'lamp': 'chime.Lamp'},
                          derive={'chime.Level': {'get': 'lamp.fuel'}})))
        self.start()
        with self.db:
            timeline.mark(self.db, 'side', 0, branch=True, activate=False)
        self.play(pulse('Sleep', who='body'), 'side')
        prior = self.play(pulse(ticks=8), 'side')
        self.assertTrue(prior['evolution']['pending'])
        args = self.db, 'fixture', 'side', 'upgrade'
        data(self.new, 'Gauge')['derive']['chime.Level'] = True
        with setting.use_manifests(self.new), self.assertRaisesRegex(ValueError, 'output shape'):
            upgrade.preview(*args)
        data(self.new, 'Gauge')['derive']['chime.Level'] = 7
        with setting.use_manifests(self.new):
            plan = upgrade.preview(*args)
            result = upgrade.apply(*args, plan['digest'])
        self.assertEqual(timeline.active(self.db), ('main', 0, 0))
        self.assertEqual(result['parent'], timeline.position(self.db, 'side')[1])
        migrated = timeline.load(self.db, result['node'])
        self.assertEqual(migrated['evolution']['pending'], prior['evolution']['pending'])
        self.assertEqual(migrated['evolution']['programs']['chime.Gauge']['derive']['chime.Level'], 7)
        with self.assertRaises(ValueError):
            self.play(pulse(ticks=1), 'upgrade')
        self.play(pulse('Stay'), 'upgrade')

    def test_approval_bound_to_catalog_position_save_and_target(self):
        self.start()
        with setting.use_manifests(self.new):
            digest = upgrade.preview(*self.args)['digest']
            for save, target, approval in [('fixture', 'upgrade', '0'*64), ('other', 'upgrade', digest),
                                            ('fixture', 'other', digest)]:
                with self.assertRaisesRegex(ValueError, 'Approval'):
                    upgrade.apply(self.db, save, 'main', target, approval)
            self.play(wait(1))
            with self.assertRaisesRegex(ValueError, 'Approval'):
                upgrade.apply(*self.args, digest)
            with self.db:
                timeline.move(self.db, 0, branch='main')
            with self.assertRaisesRegex(ValueError, 'Approval'):
                upgrade.apply(*self.args, digest)
            digest = upgrade.preview(*self.args)['digest']
        data(self.new, 'Burn')['evolution']['rate'] = -3
        with setting.use_manifests(self.new), self.assertRaisesRegex(ValueError, 'Approval'):
            upgrade.apply(*self.args, digest)
        with self.assertRaises(FileNotFoundError):
            timeline.position(self.db, 'upgrade')
        self.assertEqual(len(list(timeline.iter_nodes(self.db))), 2)

    def test_refuse_unmapped_catalog_and_invalid_rate(self):
        self.start()
        info = self.db.info()
        self.db.begin()
        with setting.use_manifests(self.new):
            self.assertIn('chime.Burn', upgrade.preview(*self.args)['changes']['programs'])
        for name, edit in [
            ('version', lambda m: m['chime'].update(version='1.0.0')),
            ('downgrade', lambda m: m['chime'].update(version='0.9.0')),
            ('noop', lambda m: data(m, 'Burn')['evolution'].update(rate=-1)),
            ('clock', lambda m: data(m, 'Burn').update(clock='chime.Real')),
            ('invalid', lambda m: data(m, 'Burn')['evolution'].update(rate=2**60)),
            ('fraction', lambda m: data(m, 'Burn')['evolution'].update(rate='-1/2')),
            ('profile', lambda m: data(m, 'Traveler')['identity'].update(name='Other')),
            ('metadata', lambda m: m['chime']['resources'][0].update(metadata={'name': 'Other'})),
            ('cost', lambda m: data(m, 'World')['domains']['jobs']['actions']['chime.Repair'].update(cost=True)),
            ('bridge', lambda m: data(m, 'World')['domains']['bridges']['chime.Radio'].update(delay=3)),
            ('graph', lambda m: data(m, 'World')['domains']['graph']['nodes']['lamp']['properties'].update(fuel=9)),
            ('action', lambda m: data(m, 'World')['domains']['actions']['chime.Ring'].update(duration=2)),
        ]:
            new = deepcopy(self.new)
            edit(new)
            with self.subTest(name=name), setting.use_manifests(new), self.assertRaises(ValueError):
                upgrade.preview(*self.args)
        self.assertEqual(self.db.info(), info)

    def test_unmapped_live_state(self):
        self.start(lambda rt: rt.update(program_watches={'chime.Dream': {'unknown': 1}}))
        with setting.use_manifests(self.new), self.assertRaisesRegex(ValueError, 'Unmapped evolution'):
            upgrade.preview(*self.args)

    def test_refuse_unsettled_or_unmapped_commitments(self):
        self.start()
        self.play(pulse('Sleep', who='body'))
        self.play(pulse('Walk', 1, to='node:tower'))
        before = self.play(pulse('Ring', 1))
        for edit in (lambda rt: rt['queue'].pop(0),
                     lambda rt: rt['queue'].append(rt['queue'][-1]),
                     lambda rt: rt['jobs']['last'].update({'chime.Dream': 1}),
                     lambda rt: rt['programs']['chime.Burn']['evolution'].update(rate=-3),
                     lambda rt: rt.update(program_remainders={'chime.Dream': {'unknown': [1, 2]}})):
            snapshot = deepcopy(before)
            edit(snapshot['evolution'])
            with setting.use_manifests(self.new), self.assertRaises(ValueError):
                upgrade._migrate(snapshot)

    def test_rollback_including_branch_promotion_and_cas(self):
        self.start()
        self.play(wait(1))
        append = timeline.append

        def snapshot():
            return self.db.info(), [(node, parent, step, timeline.reader(self.db, node).root)
                                    for node, parent, step in timeline.nodes(self.db)]

        def fail(*args, **kwargs):
            node = append(*args, **kwargs)
            self.assertEqual(timeline.position(self.db, 'upgrade')[1], node)
            receipt = {'branch': 'upgrade', 'node': node}
            self.db.store_receipt('probe', 'digest', receipt)
            self.assertEqual(self.db.receipt('probe'), receipt)
            raise RuntimeError('after append')

        with setting.use_manifests(self.new), patch.object(timeline, 'append', fail):
            digest = upgrade.preview(*self.args)['digest']
            for nested in (False, True):
                if nested:
                    self.db.begin(write=True)
                    timeline.mark(self.db, 'keep', 0, branch=False)
                before = snapshot()
                with self.assertRaisesRegex(RuntimeError, 'after append'):
                    upgrade.apply(*self.args, digest)
                self.assertEqual(self.db.in_transaction, nested)
                self.assertEqual(snapshot(), before)
                self.assertIsNone(self.db.receipt('probe'))
        self.db.rollback()
        self.assertNotIn('keep', self.db.info()['tags'])

    def test_cli_explicit_scope_and_modes(self):
        self.start()
        self.enterContext(offline_environment())
        self.enterContext(story.user_scope.offline())
        opts = ['--save', 'fixture', '--branch', 'main', '--target', 'upgrade']
        with patch.object(archive, 'locked', return_value=nullcontext()) as lock, \
                patch.object(story, 'database', return_value=nullcontext(self.db)) as database, \
                patch('resource_library.scoped_manifests', side_effect=lambda: setting.use_manifests(self.new)), \
                redirect_stderr(StringIO()):
            for args in [['preview'], ['apply', *opts]]:
                with self.assertRaises(SystemExit):
                    upgrade.main(args)
            lock.assert_not_called()
            with redirect_stdout(StringIO()) as out:
                upgrade.main(['preview', *opts])
            self.db.rollback()  # real story.database closes the read transaction
            database.assert_called_with(story.slot('fixture'), 'ro')
            with redirect_stdout(StringIO()) as result:
                upgrade.main(['apply', *opts, '--approved-digest', json.loads(out.getvalue())['digest']])
            database.assert_called_with(story.slot('fixture'), 'rw')
            self.assertEqual(lock.call_count, 2)
            self.assertEqual(json.loads(result.getvalue())['node'], 1)
