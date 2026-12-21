"""真实内存图：值复制、递归结构、拒绝无效事务及不经动作的写入。"""
from pathlib import Path

import meanwhile_v2
import msgpack
import pytest

from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.contracts import ApplyRequest, AuthorityToken, ErrorCode, QueryRequest, ScopeGrant, StoreOptions
from meanwhile.sdk import compile_blueprint
from meanwhile.sdk.mw import compile_mw, parse_mw

SOURCE = (Path(__file__).resolve().parents[2] / 'docs/v2/examples/values.mw').read_text(encoding='utf8')
ITEM = dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id='item')))


def token(purpose):
    return AuthorityToken(principal='tester', purpose=purpose, auth_epoch=1,
                          scope_grants={'s': ScopeGrant(perms=['read', 'write', 'author'])})


def price(cents):
    return dict(t='map', v=dict(cents=dict(t='int', v=cents), currency=dict(t='str', v='USD')))


def test_value_projection_copy_and_atomic_validation():
    doc = parse_mw(SOURCE)
    assert compile_mw(SOURCE) == compile_blueprint([doc])
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('test', 'memory:', StoreOptions(docs=[doc], roots=['demo.values']))
    service = WorkspaceService(engine)

    def apply(rev, action, **args):
        req = ApplyRequest(expected_rev=rev, token=token('user_write'), batch={
            'request_id': f'{action}-{rev}',
            'commands': [dict(scope='s', action='demo.values.' + action, args=args)]})
        assert service.apply('test', req)['revision'] == rev + 1

    def read(rev):
        reply = service.query('test', QueryRequest(token=token('user_query'), query='demo.values.Detail',
                                                   params=dict(item=ITEM)))
        assert reply['complete'] and reply['revision'] == rev
        return unpack_value(reply['data'])[0]

    def edit(cents):
        command = dict(op='set_component', target=ITEM['v'], comp='demo.values.Offer', fields=dict(sale=price(cents)))
        req = dict(branch='main', expected_rev=3, request_id=f'edit-{cents}', token=token('user_write').model_dump(),
                   ops=[command])
        return engine.blueprint('test', dict(cmd='blueprint_graph_edit', branch='main', graph_edit=req))

    apply(0, 'Initialize')
    assert read(1) == dict(sale=dict(cents=800, currency='CNY'), original=dict(cents=900, currency='CNY'),
                           last=None, starts=1, width=320, offset=5,
                           menu=dict(title='Store', children=[dict(title='Games', children=[])]))
    apply(1, 'Reprice', item=ITEM, cents=dict(t='int', v=600))
    current = read(2)
    assert current['last'] == dict(cents=800, currency='CNY')
    assert current['sale'] == dict(cents=600, currency='CNY')
    assert current['original']['cents'] == 900
    # 负数在第二次 set 才触发约束，第一次写入的 last 也必须回滚。
    with pytest.raises(MeanwhileError) as error:
        apply(2, 'Reprice', item=ITEM, cents=dict(t='int', v=-1))
    assert error.value.code == ErrorCode.SCHEMA_INVALID
    assert read(2) == current
    for invalid in [price(-1), dict(t='map', v={}), dict(t='map', v={**price(1)['v'], 'extra': price(2)})]:
        with pytest.raises(MeanwhileError) as error:
            apply(2, 'Replace', item=ITEM, price=invalid)
        assert error.value.code == ErrorCode.SCHEMA_INVALID
    apply(2, 'Replace', item=ITEM, price=price(450))
    assert read(3)['sale'] == dict(cents=450, currency='USD')
    with pytest.raises(MeanwhileError) as error:
        edit(-1)
    assert error.value.code == ErrorCode.SCHEMA_INVALID
    assert edit(500)['revision'] == 4
    assert read(4)['sale'] == dict(cents=500, currency='USD')


def test_bootstrap_nested_fields_are_checked_before_publication():
    doc = parse_mw('''pack demo.seed @1
        enum Currency { USD, CNY }
        component Price { cents: int, currency: Currency, owner: node, check NonNegative: cents >= 0 }
        component Offer on node { prices: [Price] }''')
    engine = NativeEngine(meanwhile_v2, msgpack)

    def open_store(cents, currency='USD', owner=ITEM):
        row = price(cents)
        row['v'].update(owner=owner, currency=dict(t='str', v=currency))
        components = {'demo.seed.Offer': {'prices': dict(t='list', v=[row])}}
        engine.open('seed', 'memory:', StoreOptions(docs=[doc], initial_nodes={'s': ['item']},
                                                     initial_components={'s': {'item': components}}))

    missing = dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id='missing')))
    for args in [(-1,), (100, 'BAD'), (100, 'USD', missing)]:
        with pytest.raises(MeanwhileError):
            open_store(*args)
    open_store(100)
