"""Dependency and migration planning uses synthetic documents without accessing a world."""
from types import SimpleNamespace

from meanwhile.apps.core.blueprint_plan import select
from meanwhile.apps.core.workspace import digest
from meanwhile.contracts.blueprints import BlueprintDraft


def doc(key, version=1, *, needs=(), steps=(), **fields):
    return {'format': 'meanwhile.blueprint/2', 'pack': {'id': key, 'version': version},
            'requires': [dict(id=k, version=v) for k, v in needs],
            'migrations': [{'id': f'step_{v}_{version}', 'from': v, 'to': version, 'steps': []} for v in steps],
            **fields}


def plan(before, available, *changes, roots=None, **options):
    versions = {}
    for d in available:
        versions.setdefault(d['pack']['id'], {})[d['pack']['version']] = d
    state = {'docs': before, 'roots': [d['pack']['id'] for d in before] if roots is None else roots}
    draft = BlueprintDraft(branch='main', expected_rev=1, source_lock_id=digest('lock'), request_id='test',
                           changes=[dict(**d['pack'], op=op, candidate_digest=digest(d)) for op, d in changes],
                           **options)
    return select(state, draft, library=SimpleNamespace(versions=versions))


def test_explicit_same_version_replacement_and_retained_dependencies():
    base = doc('base')
    changed = doc('base', components={'New': {'target': 'node'}})
    item = doc('item', needs=[('base', 1)])
    result = plan([base], [changed, item], ('add', item))
    assert not result.blockers and result.docs == [base, item]
    assert plan([base], [changed], ('add', changed)).blockers
    result = plan([base], [changed], ('replace_same_version', changed))
    assert not result.blockers and result.docs == [changed]
    assert result.diff['data'][0]['path'] == 'base.components.New'
    # Promotion does not need the library or replace the locked document.
    result = plan([base, item], [], ('add', base), roots=['item'], installation=[dict(id='base', mode='rules_only')])
    assert not result.blockers and result.roots == ['base', 'item']
    updated = doc('item', 2)
    result = plan([base, item], [updated], ('upgrade', updated), roots=['item'])
    assert result.roots == ['base', 'item'] and 'retained_root: base' in result.warnings


def test_enum_changes_are_data_declarations():
    base = doc('base', enums={'Status': {'open': True, 'values': ['pending']}})
    item = doc('item', needs=[('base', 1)], extend_enums={'base.Status': {'values': ['done']}})
    result = plan([], [base, item], ('add', item))
    assert [row['path'] for row in result.diff['data']] == ['base.enums.Status', 'item.extend_enums.base.Status']
    assert not result.diff['behavior']


def test_complete_dependency_paths_conflicts_cycles_and_protected_boundaries():
    app = doc('app', needs=[('item', 1)])
    item = doc('item', needs=[('base', 1)])
    result = plan([], [app, item], ('add', app))
    assert result.blockers == ['missing_dependency: app -> item@1 -> base@1']
    cyclic = doc('base', needs=[('item', 1)])
    assert any('dependency_cycle' in b for b in plan([], [app, item, cyclic], ('add', app)).blockers)
    privileged = doc('base', actions={'Sync': {'required_perm': 'system_sync', 'body': []}})
    result = plan([], [app, item, privileged], ('add', app))
    assert not result.blockers and 'protected_declaration: base.actions.Sync' in result.warnings
    assert result.diff['permissions'][0]['path'] == 'base.actions.Sync'
    replacement = doc('base', actions={'Sync': {'required_perm': 'write', 'body': []}})
    assert plan([privileged], [replacement], ('replace_same_version', replacement)).blockers == [
        'trusted_change_required: base.actions.Sync']
    changed = doc('base', 2)
    result = plan([app, item, doc('base')], [changed], ('upgrade', changed), roots=['app'])
    assert 'app -> item@1 -> base@1' in result.blockers[0]


def test_explicit_migration_paths_and_linked_compatible_intermediates():
    before = [doc('app', needs=[('base', 1)]), doc('base')]
    a2 = doc('app', 2, needs=[('base', 2)], steps=[1])
    a3 = doc('app', 3, needs=[('base', 3)], steps=[1])
    a4 = doc('app', 4, needs=[('base', 4)], steps=[2, 3])
    b2, b3, b4 = (doc('base', version) for version in (2, 3, 4))
    docs = [a2, a3, a4, b2, b3, b4]
    changes = [('upgrade', a4), ('upgrade', b4)]
    assert any('ambiguous_migration_path' in b for b in plan(before, docs, *changes).blockers)
    result = plan(before, docs, *changes, paths={'app': [digest(a3)]})
    assert not result.blockers and result.stages == [[a3, b3]]
    result = plan(before, docs, *changes, paths={'app': ['step_1_2', 'step_2_4']})
    assert not result.blockers and result.stages == [[a2, b2]]
    result = plan(before, [a2, a4, b4], *changes)
    assert any('intermediate_dependency: app@2 -> base@2' in b for b in result.blockers)
