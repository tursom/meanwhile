"""具名约束在真实内存图中的写入、回滚与升级边界。"""
from pathlib import Path

import meanwhile_v2
import msgpack
import pytest

from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.contracts import ApplyRequest, AuthorityToken, ErrorCode, QueryRequest, ScopeGrant, StoreOptions
from meanwhile.sdk import compile_blueprint
from meanwhile.sdk.mw import compile_mw, parse_mw

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = (ROOT / 'packs/std/checks/blueprint.mw').read_text(encoding='utf8')
EXAMPLE = (ROOT / 'docs/v2/examples/checks.mw').read_text(encoding='utf8')
ITEM = dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id='item')))
SOURCE = EXAMPLE + '''
action Split(item: node) requires write {
    set item:Offer.sale.cents = 1200
    set item:Offer.original.cents = 1300
}
action History(item: node, cents: int) requires write {
    set item:Offer.history = [null, { cents: cents }]
}
action BadWindow(item: node) requires write { set item:Offer.window.begin = 10 }
action BadOriginal(item: node) requires write { set item:Offer.original.cents = -1 }
action Clear(item: node) requires write { set item:Offer.key = "" }
action Request(request: HistoryRequest) requires read { check request.days > 0 }
view Window(request: HistoryRequest) { project { days: request.days } }
component Bounds<T: number> {
    lower: T, upper: T,
    check Sorted: std.checks::ordered<T>(lower, upper)
}
component Filter on node {
    bounds: Bounds<int>,
    settings: component { limit: int = 0, check Positive: limit > 0 },
}
action Create(low: int, high: int, limit: int) requires write {
    node filter { Filter { bounds: { lower: low, upper: high }, settings: { limit } } }
}
action CreateDefault() requires write {
    node filter { Filter { bounds: { lower: 1, upper: 3 }, settings: {} } }
}
event Changed(item: node)
action Trigger(item: node) requires write {
    set item:Offer.sale.cents = 500
    emit Changed { item }
}
on Changed { set event.item:Offer.sale.currency = "" }
'''


def token(purpose='user_write'):
    return AuthorityToken(principal='tester', purpose=purpose, auth_epoch=1,
                          scope_grants={'s': ScopeGrant(perms=['read', 'write', 'author'])})


def number(n):
    return dict(t='int', v=n)


def apply(service, rev, name, *, preview=False, budget=None, **args):
    batch = dict(request_id=f'{rev}-{name}', preview=preview, budget=budget or {},
                 commands=[dict(scope='s', action='demo.shop.' + name, args=args)])
    result = service.apply('test', ApplyRequest(expected_rev=rev, token=token(), batch=batch))
    assert result['revision'] == rev + int(not preview)


def read(service, rev):
    reply = service.query('test', QueryRequest(token=token('user_query'), query='demo.shop.Detail',
                                               params=dict(item=ITEM)))
    assert reply['complete'] and reply['revision'] == rev
    return unpack_value(reply['data'])[0]


@pytest.fixture
def shop():
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('test', 'memory:', StoreOptions(docs=[parse_mw(LIBRARY), parse_mw(SOURCE)], roots=['demo.shop']))
    service = WorkspaceService(engine)
    apply(service, 0, 'Initialize')
    yield service, engine
    engine.close_all()


def test_checks_round_trip_with_custom_rule_and_standard_library():
    lib = parse_mw(LIBRARY)
    doc = parse_mw(SOURCE)
    assert doc['value_types']['HistoryRequest']['checks'] == {'ValidDays': 'customBusinessRule(days)'}
    assert doc['value_types']['Offer::Window']['checks'] == {'Ordered': 'begin <= end'}
    assert doc['components']['Offer']['checks']['KeyRequired'] == 'std.checks.nonEmpty(key)'
    assert compile_mw(SOURCE, dependencies=[lib]) == compile_blueprint([lib, doc])


def test_checks_run_on_the_merged_candidate_and_roll_back_the_whole_batch(shop):
    service, _ = shop
    before = dict(sale=600, original=900)
    assert read(service, 1) == before
    for action, params, path, rule in [
        ('SetSale', dict(cents=number(901)), 'Offer', 'PriceOrder'),
        ('Split', {}, 'Offer', 'PriceOrder'),
        ('Clear', {}, 'Offer', 'KeyRequired'),
        ('BadWindow', {}, 'Offer.window', 'Ordered'),
        ('History', dict(cents=number(-1)), 'Offer.history[1]', 'NonNegative'),
        ('SetSale', dict(cents=number(-1)), 'Offer.sale', 'NonNegative'),
        # 原价为负时父规则也会失败，但应优先报告最内层规则。
        ('BadOriginal', {}, 'Offer.original', 'NonNegative'),
        ('Trigger', {}, 'Offer.sale', 'CurrencyRequired'),
    ]:
        for preview in [True, False]:
            with pytest.raises(MeanwhileError) as error:
                apply(service, 1, action, preview=preview, item=ITEM, **params)
            assert error.value.code == ErrorCode.SCHEMA_INVALID
            assert path in str(error.value) and rule in str(error.value)
            assert error.value.span['rule'].endswith('.checks.' + rule)
            assert read(service, 1) == before
    apply(service, 1, 'Reprice', item=ITEM, sale=number(1200), original=number(1300))
    assert read(service, 2) == dict(sale=1200, original=1300)
    apply(service, 2, 'History', item=ITEM, cents=number(1))


def test_parameter_validation_and_budget_fail_closed(shop):
    service, _ = shop
    for days in [0, 7301]:
        request = dict(t='map', v=dict(days=number(days)))
        with pytest.raises(MeanwhileError, match='ValidDays'):
            apply(service, 1, 'Request', request=request)
        with pytest.raises(MeanwhileError, match='ValidDays'):
            service.query('test', QueryRequest(token=token('user_query'), query='demo.shop.Window',
                                               params=dict(request=request)))
    # 普通写入只需执行语句、目标和右侧表达式；不能为每层检查重新分配预算。
    with pytest.raises(MeanwhileError) as error:
        apply(service, 1, 'SetSale', item=ITEM, cents=number(700), budget={'max_vm_ops': 10})
    assert error.value.code == ErrorCode.BUDGET_EXCEEDED
    assert read(service, 1)['sale'] == 600
    apply(service, 1, 'Request', request=dict(t='map', v=dict(days=number(7300))))


def test_creation_checks_generic_and_anonymous_values_after_defaults(shop):
    service, _ = shop
    with pytest.raises(MeanwhileError, match=r'Filter\.bounds: check Sorted'):
        apply(service, 1, 'Create', low=number(4), high=number(2), limit=number(1))
    with pytest.raises(MeanwhileError, match=r'Filter\.settings: check Positive'):
        apply(service, 1, 'CreateDefault')
    # 同一 ID 仍然可用；两个被拒绝的创建都没有发布部分实体。
    apply(service, 1, 'Create', low=number(2), high=number(2), limit=number(1))


def test_graph_editor_cannot_bypass_named_rules(shop):
    service, engine = shop

    def edit(cents):
        price = dict(t='map', v=dict(cents=number(cents), currency=dict(t='str', v='CNY')))
        op = dict(op='set_component', target=ITEM['v'], comp='demo.shop.Offer', fields=dict(sale=price))
        req = dict(branch='main', expected_rev=1, request_id=f'edit-{cents}', token=token().model_dump(), ops=[op])
        return engine.blueprint('test', dict(cmd='blueprint_graph_edit', branch='main', graph_edit=req))

    for cents, rule in [(-1, 'NonNegative'), (901, 'PriceOrder')]:
        with pytest.raises(MeanwhileError, match=rule):
            edit(cents)
    assert edit(800)['revision'] == 2
    assert read(service, 2)['sale'] == 800


def test_bootstrap_checks_do_not_disclose_values():
    doc = parse_mw('''pack demo.seed @1
        component Token on node {
            text: str, check Short: len(text) < 5
        }''')
    engine = NativeEngine(meanwhile_v2, msgpack)

    def seed(value):
        fields = {'demo.seed.Token': {'text': dict(t='str', v=value)}}
        engine.open('seed', 'memory:', StoreOptions(docs=[doc], initial_nodes={'s': ['a']},
                                                     initial_components={'s': {'a': fields}}))

    with pytest.raises(MeanwhileError, match='Short') as error:
        seed('not-for-errors')
    assert 'not-for-errors' not in str(error.value)
    seed('ok')
    engine.close_all()


def test_dependency_change_revalidates_persisted_values():
    def docs(version, limit):
        return [parse_mw(f'pack demo.rules @{version} fn valid(n: int) -> bool {{return n <= {limit}}}'),
                parse_mw(f'''pack demo.shop @{version} use demo.rules @{version}
                    component Amount {{ n: int, check Allowed: demo.rules::valid(n) }}
                    component Item on node {{ amount: Amount }}
                    node item {{ Item {{ amount: {{ n: 10 }} }} }}''')]
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('test', 'memory:', StoreOptions(docs=docs(1, 10), roots=['demo.shop']))
    apply(WorkspaceService(engine), 0, 'Initialize')
    state = engine.blueprint('test', dict(cmd='blueprint_state', branch='main'))
    req = dict(cmd='blueprint_preview', branch='main', expected_rev=1, request_id='upgrade',
               source_lock_id=state['lock_id'], token=token().model_dump(), docs=docs(2, 9), roots=['demo.shop'])
    with pytest.raises(MeanwhileError, match='Allowed'):
        engine.blueprint('test', req)
    assert state == engine.blueprint('test', dict(cmd='blueprint_state', branch='main'))
    engine.close_all()
