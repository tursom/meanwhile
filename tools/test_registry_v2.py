"""Exercise the installed SDK and Rust compiler through the real isolated worker."""
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest
from fastapi import HTTPException

from meanwhile.contracts import BudgetLimit
from meanwhile.contracts.packaging import digest, fingerprint, parse_manifest, provides, serialize
from meanwhile.sdk import Blueprint, compile_blueprint, field, statement
from meanwhile.sdk.sources import read_document
from registry.backend.validation import validate

ROOT = Path(__file__).resolve().parents[1]


def uid(name):
    return str(uuid5(NAMESPACE_URL, name))


def resource(key, kind, data):
    return dict(id=key, resource_id=uid(key), resource_version='1.0.0', type=kind, data=data)


def package(name, *resources, deps=(), version='1.0.0'):
    return dict(format='meanwhile.package/2', id=name, package_id=uid(name), version=version,
                requires={p['id']: p['version'] for p in deps},
                dependency_ids={p['id']: p['package_id'] for p in deps}, resources=list(resources))


def payload(root, *packages):
    dependencies = {p['id']: serialize(p) for p in packages}
    pins = {name: dict(namespace='official', version=version, sha256=digest(dependencies.get(name, '').encode()))
            for name, version in root['requires'].items()}
    return dict(raw=serialize(root), requires=pins, dependencies=dependencies)


def rejected(request, reason=''):
    with pytest.raises(HTTPException) as error:
        validate(**request)
    assert error.value.status_code == 422
    assert reason in error.value.detail


def test_real_blueprint_and_release_identity():
    doc = dict(read_document(ROOT / 'packs/std/time_wall/blueprint.mw'))
    # Registry coordinates are single identifiers, unlike dotted SDK pack IDs.
    doc['pack']['id'] = 'clock'
    doc.setdefault('actions', {})['Record'] = dict(
        required_perm='write', params={'who': 'ref(node)'},
        body=[statement('patch', target='who', component='ObservedAt', fields={'at': '1'})])
    root = package('clock', resource('clock.Blueprint', 'core.Blueprint', doc))
    request = payload(root)
    inspection = validate(raw=request['raw'])
    assert inspection == dict(id='clock', package_id=root['package_id'], version=root['version'],
                              provides=provides(root), requires={}, dependency_ids={})
    result = validate(**request)
    assert result['provides'] == inspection['provides']
    assert result['digest'] == fingerprint(root)
    assert result['validator'] == 'meanwhile_v2:' + bytes(compile_blueprint([doc]).pack_digest).hex()
    doc['components']['ObservedAt']['ephemeral'] = True
    rejected(payload(root), 'EPHEMERAL_WRITE_FORBIDDEN clock.actions.')


def test_native_dependency_resolution_and_diamond():
    component = dict(target='node', fields={'count': field('int')})
    action = dict(required_perm='write', params={'who': 'ref(node)'}, body=[
        statement('patch', target='who', component='base.Counter', fields={'count': '1'})])
    base = package('base', resource('base.Counter', 'core.Component', component), version='2.3.4')
    left = package('left', resource('left.Reset', 'core.Action', action), deps=[base])
    right = package('right', deps=[base])
    doc = Blueprint('root').require('right').require('left').document()
    root = package('root', resource('root.All', 'core.Blueprint', doc), deps=[left, right])
    expected = compile_blueprint([Blueprint('base', 2).component('Counter', **component),
                                  Blueprint('left').require('base', 2).action('Reset', **action),
                                  Blueprint('right').require('base', 2), doc])
    result = validate(**payload(root, right, base, left))
    assert result['validator'] == 'meanwhile_v2:' + bytes(expected.pack_digest).hex()
    component['edge_index'] = True
    rejected(payload(root, left, right, base), 'SCHEMA_INVALID base.components.Counter')


def test_exact_closure_and_pin_bindings():
    base = package('base', version='1.2.3')
    middle = package('middle', deps=[base])
    root = package('root', deps=[middle])
    request = payload(root, middle, base)
    assert validate(raw=request['raw'])['requires'] == root['requires']
    rejected(payload(root, middle), '缺少依赖')
    rejected(payload(root, middle, base, package('unused')), '未声明')
    rejected(payload(root, middle, dict(base, version='1.2.4')), '版本')
    rejected(payload(root, middle, dict(base, package_id=uid('other'))), '包身份')
    rejected(payload(root, middle, dict(base, package_id=root['package_id'])), '重复')
    request['dependencies']['base'] = serialize(dict(base, id='wrong'))
    rejected(request, '名称')
    request = payload(root, middle, base)
    request['dependencies']['middle'] += '\n'
    rejected(request, '摘要')
    request['requires']['middle']['version'] = '1.0.1'
    rejected(request, 'requires')
    rejected(dict(request, requires={'middle': {}}))
    rejected(dict(request, dependencies=None))
    rejected(dict(request, requires=None, dependencies=None))


def test_rust_detects_transitive_cycle():
    a = package('a', deps=[package('b')])
    b = package('b', deps=[a])
    rejected(payload(package('root', deps=[a]), a, b), 'CYCLE_DETECTED')


def test_graph_budget_does_not_accept_ignored_keys():
    budget = BudgetLimit().model_dump() | {'max_typo': 8}
    graph = statement('traverse', direction='incoming', max_depth=2, budget=budget)
    query = {'body': [statement('graph_op', graph=graph)]}
    rejected(payload(package('demo', resource('demo.Walk', 'core.Query', query))), 'max_typo')


@pytest.mark.parametrize('change', [
    {'format': 'meanwhile.blueprint/1'}, {'extra': True}, {'pack': {'id': 'other', 'version': 1}},
    {'pack': {'id': 'demo', 'version': 2}}, {'requires': [{'id': 'undeclared', 'version': 1}]},
    {'components': {'Bad': ['node']}}, {'components': {'Bad': {'target': 0}}},
    {'components': {'Bad': {'target': 'node', 'fields': {'v': ['int', None, None, 3]}}}},
    {'actions': {'Bad': {'required_perm': 1, 'body': []}}},
    {'actions': {'Bad': {'required_perm': 'write', 'body': [{'op': 'yield_boundary', 'extra': 1}]}}},
])
def test_malformed_or_misbound_document(change):
    doc = Blueprint('demo').document() | change
    rejected(payload(package('demo', resource('demo.Doc', 'core.Blueprint', doc))))


@pytest.mark.parametrize('section, spec', [('enums', [False, ['done']]), ('extend_enums', [['more']])])
def test_enum_declarations_require_named_fields(section, spec):
    doc = Blueprint('demo').document() | {section: {'Status': spec}}
    root = package('demo', resource('demo.Doc', 'core.Blueprint', doc))
    rejected({'raw': serialize(root)}, f'{section} 必须是命名声明表')


def test_embedded_blueprint_cannot_omit_or_duplicate_dependencies():
    dep = package('dep')
    doc = Blueprint('demo').document()
    root = package('demo', resource('demo.Doc', 'core.Blueprint', doc), deps=[dep])
    for deps in ([], [{'id': 'dep', 'version': 2}], [{'id': 'dep', 'version': 1}] * 2):
        doc['requires'] = deps
        rejected(payload(root, dep), '蓝图依赖')
        rejected({'raw': serialize(root)}, '蓝图依赖')


@pytest.mark.parametrize('item', [
    resource('demo.Bad', 'core.Unknown', {}), resource('demo.Bad', 'demo.Unknown', {}),
    resource('demo.Bad', 'core.Action', {'effects': []}), resource('demo.Bad', 'core.System', {}),
    resource('demo.Bad', 'core.Blueprint', Blueprint('demo').document()),
    dict(resource('demo.Bad', 'core.Action', {}), extends='demo.Valid'),
])
def test_no_ignored_resources(item):
    valid = resource('demo.Valid', 'core.Action', {})
    rejected(payload(package('demo', valid, item)))


def test_inspect_rejects_unknown_type_before_resolving_dependencies():
    item = resource('demo.Bad', 'core.Unknown', {})
    rejected({'raw': serialize(package('demo', item, deps=[package('dep')]))})


def test_data_declarations_references_and_exact_scalar_types():
    schema = resource('base.Note', 'core.ResourceType', {'fields': {
        'count': {'type': 'integer', 'required': True}, 'next': {'type': 'ref', 'target': 'base.Note'}}})
    base = package('base', schema)
    item = resource('app.Note', 'base.Note', {'count': 7, 'next': 'app.Note'})
    root = package('app', item, deps=[base])
    assert validate(**payload(root, base))['provides'] == provides(root)
    for data in ({}, {'count': True}, {'count': 3, 'extra': 1}, {'count': 4, 'next': 'app.Missing'}):
        item['data'] = data
        rejected(payload(root, base))
    item['data'] = {'count': 5}
    rejected(payload(package('app', item, deps=[package('mid', deps=[base])]),
                     package('mid', deps=[base]), base), '直接依赖')
    schema['data'] = {}
    rejected(payload(root, base), '声明')


def test_conflicting_resource_revision():
    action = resource('base.A', 'core.Action', {})
    dep = package('base', action)
    other = dict(action, id='app.A', data={'required_perm': 'author', 'body': []})
    rejected(payload(package('app', other, deps=[dep]), dep), '资源修订冲突')


@pytest.mark.parametrize('name', ['life', 'human'])
def test_legacy_programs_are_content_pinned(name):
    raw = (ROOT / 'registry/tests/fixtures/fantasy' / f'{name}.yaml').read_text(encoding='utf-8')
    result = validate(raw=raw, requires={}, dependencies={})
    assert result['validator'].endswith('+pinned:' + name)
    manifest = parse_manifest(raw)
    manifest['resources'][0]['data']['unknown'] = True
    rejected(dict(raw=serialize(manifest), requires={}, dependencies={}))
