"""Public v2 equivalents of scope switches, partial previews and memory-index boundaries."""
import json
from pathlib import Path

import meanwhile_v2
import msgpack
import pytest

from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.core.local import read_packs
from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.contracts import ApplyRequest, AuthorityToken, QueryRequest, ScopeGrant, StoreOptions
from meanwhile.sdk import Blueprint, compile_blueprint, field, statement
from meanwhile.sdk.mw import parse_mw


def ref(scope, name):
    return dict(t='ref', v=dict(origin='persistent', scope=scope, id=dict(kind='node', id=name)))


def token(scope, *, write=False):
    return AuthorityToken(principal='tester', auth_epoch=1, purpose='user_write' if write else 'user_query',
                          scope_grants={scope: ScopeGrant(perms=['read', 'write', 'author'] if write else ['read'])})


def db(tmp_path, pack, nodes):
    docs = [doc for doc in read_packs(Path('packs')) if doc['pack']['id'] == pack]
    engine = NativeEngine(meanwhile_v2, msgpack)
    uri = f'sqlite:{tmp_path / "private"}'
    engine.open('test', uri, StoreOptions(docs=docs, initial_nodes=nodes))
    return WorkspaceService(engine), docs, uri


def submit(service, scope, revision, commands, *, preview=False):
    req = ApplyRequest(expected_rev=revision, token=token(scope, write=True), batch={
        'request_id': f'write-{revision}', 'preview': preview, 'commands': [
            dict(scope=scope, action=action, args=args) for action, args in commands]})
    return service.apply('test', req)


def query(service, scope, name, **params):
    result = service.query('test', QueryRequest(token=token(scope), query=name, params=params))
    assert result['complete'] and result['status'] == 'done'
    return unpack_value(result['data'])


@pytest.mark.parametrize('backend', ['sqlite', 'blobdb'])
def test_mw_enum_storage_and_symbolic_projection_after_reopen(tmp_path, backend):
    doc = parse_mw('''pack demo.orders @1
        enum State { pending, paid }
        component Order on node { state: State = .pending, label: str }
        action Create() requires write {
            node order id "order" { Order { state: .pending, label: "pending" } }
        }
        action Pay(order: node) requires write {
            guard State.pending == order:Order.state
            set order:Order.state = .paid
            check order:Order.state == .paid
        }
        view Read(order: node) {
            project { state: order:Order.state, label: order:Order.label,
                paid: order:Order.state == State.paid,
                code: match order:Order.state { .pending => 10, .paid => 20 } }
        }
    ''')
    engine = NativeEngine(meanwhile_v2, msgpack)
    service = WorkspaceService(engine)
    uri = f'{backend}:{tmp_path / "orders"}'
    options = StoreOptions(docs=[doc])
    order = ref('s', 'order')
    engine.open('test', uri, options)
    try:
        submit(service, 's', 0, [('demo.orders.Create', {})])
        for rev, state in enumerate(('pending', 'paid'), 1):
            engine.close('test')
            engine.open('test', uri, options)
            assert query(service, 's', 'demo.orders.Read', order=order) == [
                dict(state=state, label='pending', paid=rev == 2, code=10 * rev)]
            if rev == 1:
                submit(service, 's', rev, [('demo.orders.Pay', dict(order=order))])
    finally:
        engine.close('test')


def test_context_scope_switch_and_interrupted_preview(tmp_path):
    service, _, _ = db(tmp_path, 'std.time_stepped', {'night': ['clock', 'alarm'], 'day': ['clock']})
    for rev, (scope, now) in enumerate([('night', 0), ('day', 99)], 1):
        submit(service, scope, rev, [('std.time_stepped.Initialize', dict(clock=ref(scope, 'clock'),
               now=dict(t='int', v=now), unit=dict(t='str', v='PRIVATE-' + scope)))])
    clock = ref('night', 'clock')
    submit(service, 'night', 3, [('std.time_stepped.Schedule', dict(clock=clock, item=ref('night', 'alarm'),
                                                             at=dict(t='int', v=2)))])
    pending = submit(service, 'night', 4, [('std.time_stepped.Advance', dict(clock=clock, delta=dict(t='int', v=5)))],
                     preview=True)
    assert pending['status'] == 'suspended' and 'PRIVATE' not in json.dumps(pending)
    barrier, = pending['barriers']
    assert unpack_value(barrier['input_slice'])['at'] == 2
    assert service.head('test', 'main') == 4
    for scope, expected in [('night', 0), ('day', 99), ('night', 0)]:
        assert query(service, scope, 'std.time_stepped.Clock', clock=ref(scope, 'clock')) == [{'now': expected}]
    with pytest.raises(MeanwhileError):
        query(service, 'day', 'std.time_stepped.Clock', clock=clock)


def test_retention_and_ownership_across_word_boundary_and_reopen(tmp_path):
    ids = [f'e{i}' for i in range(33)]
    service, docs, uri = db(tmp_path, 'std.cognition', {'s': ['anna', 'other', *ids]})
    actor, other = ref('s', 'anna'), ref('s', 'other')
    for rev, name in enumerate(ids, 1):
        submit(service, 's', rev, [('std.cognition.Record', dict(actor=actor, episode=ref('s', name),
                      detail=dict(t='str', v='detail-' + name), summary=dict(t='str', v='gist-' + name)))])

    def recall(owner, after=0):
        return query(service, 's', 'std.cognition.Recall', actor=owner, after=dict(t='int', v=after))

    assert [row['ordinal'] for row in recall(actor)] == list(range(1, 34))
    assert not recall(other)
    change = dict(actor=actor, episode=ref('s', 'e32'), loss=dict(t='int', v=31))
    with pytest.raises(MeanwhileError):
        submit(service, 's', 34, [('std.cognition.Decay', dict(change, actor=other))])
    assert service.head('test', 'main') == 34
    submit(service, 's', 34, [('std.cognition.Decay', change)])
    service.engine.close('test')
    service.engine.open('test', uri, StoreOptions(docs=docs))
    assert recall(actor, 32) == [{'stage': 'gist', 'ordinal': 33, 'text': 'gist-e32'}]
    submit(service, 's', 35, [('std.cognition.Decay', dict(change, loss=dict(t='int', v=40)))])
    assert recall(actor, 32) == [] and len(recall(actor)) == 32
    assert not recall(other)


@pytest.mark.parametrize('bad', [dict(component='undeclared.Fact'), dict(target='edge'),
                                 dict(fields={'../path': '1'}), dict(fields={'x': 'unbound'}),
                                 dict(select='*'), dict(op='unregistered')])
def test_graph_ir_rejects_undeclared_writes(bad):
    doc = Blueprint('example').component('Fact', target='node', fields={'x': field('int')})
    patch = statement('patch', target='node', component='Fact', fields={'x': '1'})
    params = {'node': 'ref(node)', 'edge': 'ref(edge)'}
    doc.action('Valid', params=params, required_perm='write', body=[patch]).compile()
    invalid = doc.document()
    invalid['actions']['Valid']['body'][0].update(bad)
    with pytest.raises(meanwhile_v2.MeanwhileNativeError):
        compile_blueprint([invalid])
