"""API 模型在真实内存图中的构造、传参、字典投影与逐层校验。"""
from pathlib import Path

import meanwhile_v2
import msgpack
import pytest

from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.contracts import ApplyRequest, AuthorityToken, ErrorCode, QueryRequest, ScopeGrant, StoreOptions
from meanwhile.sdk import compile_blueprint
from meanwhile.sdk.mw import compile_mw, parse_mw

SOURCE = (Path(__file__).resolve().parents[2] / 'docs/v2/examples/api_types.mw').read_text(encoding='utf8')
SAMPLE = dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id='sample')))


def token(purpose):
    return AuthorityToken(principal='tester', purpose=purpose, auth_epoch=1,
                          scope_grants={'s': ScopeGrant(perms=['read', 'write', 'author'])})


def obj(**fields):
    return dict(t='map', v=fields)


def number(n):
    return dict(t='int', v=n)


def test_match_publishes_only_the_selected_media_and_rolls_back_failed_checks():
    source = (Path(__file__).resolve().parents[2] / 'docs/v2/examples/media_match.mw').read_text(encoding='utf8')
    doc = parse_mw(source)
    assert compile_mw(source) == compile_blueprint([doc])
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('test', 'memory:', StoreOptions(docs=[doc], roots=['demo.preview']))
    service = WorkspaceService(engine)

    def apply(rev, action, **args):
        request = ApplyRequest(expected_rev=rev, token=token('user_write'), batch={
            'request_id': f'{action}-{rev}',
            'commands': [dict(scope='s', action='demo.preview.' + action, args=args)]})
        assert service.apply('test', request)['revision'] == rev + 1

    def detail(rev):
        reply = service.query('test', QueryRequest(token=token('user_query'), query='demo.preview.Detail',
                                                  params=dict(card=SAMPLE)))
        assert reply['complete'] and reply['revision'] == rev
        return unpack_value(reply['data'])[0]

    try:
        apply(0, 'Initialize')
        assert detail(1) == dict(label='cover', published=0, seconds=0)
        apply(1, 'Publish', card=SAMPLE, media=obj(video=obj(seconds=number(15))))
        before = detail(2)
        assert before == dict(label='15s', published=1, seconds=15)
        with pytest.raises(MeanwhileError) as error:
            apply(2, 'Publish', card=SAMPLE, media=obj(image=obj(url=dict(t='str', v=''))))
        assert error.value.code == ErrorCode.GUARD_REJECTED
        assert detail(2) == before
        apply(2, 'Publish', card=SAMPLE, media=obj(image=obj(url=dict(t='str', v='still'))))
        assert detail(3) == dict(label='still', published=2, seconds=15)
    finally:
        engine.close_all()


def response(cents=50, total=1, code=0):
    # 以逆序发送，诊断位置应取稳定键序而非输入顺序，也不能泄露动态键。
    prices = obj(privateRegion=obj(cents=number(cents)), other=obj(cents=number(1)))
    card = obj(id=number(7), prices=prices, ratings=obj(board=obj(age=dict(t='str', v='12'))))
    return obj(code=number(code), data=obj(total=number(total), items=dict(t='list', v=[card])))


def test_generic_checks_and_map_values_round_trip():
    doc = parse_mw(SOURCE)
    assert compile_mw(SOURCE) == compile_blueprint([doc])
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('test', 'memory:', StoreOptions(docs=[doc], roots=['demo.catalog']))
    service = WorkspaceService(engine)

    def apply(rev, action, **args):
        req = ApplyRequest(expected_rev=rev, token=token('user_write'), batch={
            'request_id': f'{action}-{rev}',
            'commands': [dict(scope='s', action='demo.catalog.' + action, args=args)]})
        assert service.apply('test', req)['revision'] == rev + 1

    def read(rev):
        reply = service.query('test', QueryRequest(token=token('user_query'), query='demo.catalog.Detail',
                                                   params=dict(sample=SAMPLE)))
        assert reply['complete'] and reply['revision'] == rev
        return unpack_value(reply['data'])[0]

    apply(0, 'Initialize')
    before = read(1)
    assert before == dict(count=1, cents=500, hasQuote=True, result=dict(
        code=0, data=dict(total=1, items=[dict(id=42, prices={}, ratings={})])))
    for invalid, rule in [(response(code=1), 'Success'), (response(total=0), 'Total'),
                          (response(cents=-1), 'NonNegative')]:
        with pytest.raises(MeanwhileError, match=rule) as error:
            apply(1, 'Replace', sample=SAMPLE, result=invalid)
        assert error.value.code == ErrorCode.SCHEMA_INVALID
        if rule == 'NonNegative':
            assert 'prices[#1]' in str(error.value) and 'privateRegion' not in str(error.value)
        assert read(1) == before
    apply(1, 'Replace', sample=SAMPLE, result=response())
    card = read(2)['result']['data']['items'][0]
    assert card['prices']['privateRegion']['cents'] == 50
    assert card['ratings']['board']['age'] == '12'
    engine.close_all()


def test_dictionary_keys_are_open_but_values_are_checked():
    doc = parse_mw('''pack demo.seed @1
        enum State { ready, paused }
        component Entry on node { states: Map<str, State>, refs: Map<str, node> }''')
    engine = NativeEngine(meanwhile_v2, msgpack)

    def seed(state, ref):
        fields = dict(states=obj(key=state), refs=obj(key=ref))
        engine.open('seed', 'memory:', StoreOptions(docs=[doc], initial_nodes={'s': ['sample']},
                    initial_components={'s': {'sample': {'demo.seed.Entry': fields}}}))

    ready = dict(t='str', v='ready')
    missing = dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id='missing')))
    for state, ref in [(number(1), SAMPLE), (dict(t='str', v='bad'), SAMPLE), (ready, missing)]:
        with pytest.raises(MeanwhileError):
            seed(state, ref)
    seed(ready, SAMPLE)
    engine.close_all()


def test_imported_templates_tagged_unions_and_dynamic_keys_share_runtime_validation():
    examples = Path(__file__).resolve().parents[2] / 'docs/v2/examples'
    lib = parse_mw((examples / 'api_shared.mw').read_text(encoding='utf8'))
    catalog = (examples / 'api_catalog.mw').read_text(encoding='utf8') + '''
        action Update(catalog: node, code: int, total: int) requires write {
            set catalog:Catalog.feed = {result: {code:code, data: {items: [], total: total}}}
        }
    '''
    doc = parse_mw(catalog)
    assert compile_mw(catalog, dependencies=[lib]) == compile_blueprint([lib, doc])
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('test', 'memory:', StoreOptions(docs=[lib, doc], roots=['demo.media']))
    service = WorkspaceService(engine)
    target = dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id='catalog')))

    def apply(rev, action, **args):
        req = ApplyRequest(expected_rev=rev, token=token('user_write'), batch={
            'request_id': f'{action}-{rev}',
            'commands': [dict(scope='s', action='demo.media.' + action, args=args)]})
        assert service.apply('test', req)['revision'] == rev + 1

    def read(rev, region):
        reply = service.query('test', QueryRequest(token=token('user_query'), query='demo.media.Detail',
                              params=dict(catalog=target, region=dict(t='str', v=region))))
        assert reply['complete'] and reply['revision'] == rev
        return unpack_value(reply['data'])[0]

    apply(0, 'Initialize')
    before = read(1, 'east')
    assert before == dict(preview=dict(image=dict(url='cover')), price=900, total=0)
    # 存在且值为 null 与缺键有不同结果；错误不可包含用户传入的键。
    assert read(1, 'west')['price'] is None
    with pytest.raises(MeanwhileError) as error:
        read(1, 'privateRegion')
    assert 'privateRegion' not in str(error.value)
    image = obj(url=dict(t='str', v='cover'))
    video = obj(seconds=number(15))

    def replace(preview, cents=50):
        featured = obj(preview=preview, prices=obj(east=number(cents)), region=dict(t='str', v='east'))
        apply(1, 'Replace', catalog=target, featured=featured)

    for invalid in [obj(), obj(unknown=image), obj(image=image, video=video), obj(video=image)]:
        with pytest.raises(MeanwhileError) as error:
            replace(invalid)
        assert error.value.code == ErrorCode.SCHEMA_INVALID
    with pytest.raises(MeanwhileError, match=r'preview\.video: check Duration'):
        replace(obj(video=obj(seconds=number(0))))
    with pytest.raises(MeanwhileError, match='RegionListed'):
        replace(obj(video=video), -1)
    for code, total, rule in [(1, 0, 'Success'), (0, -1, 'Total')]:
        with pytest.raises(MeanwhileError, match=rule) as error:
            apply(1, 'Update', catalog=target, code=number(code), total=number(total))
        assert error.value.span['pack_id'] == 'demo.shared'
    assert read(1, 'east') == before
    replace(obj(video=video))
    assert read(2, 'east') == dict(preview=dict(video=dict(seconds=15)), price=50, total=0)
    # 仅修改依赖模板的规则，也要用新计划重新检查已有对象。预演失败不能替换源锁。
    state = engine.blueprint('test', dict(cmd='blueprint_state', branch='main'))
    shared = (examples / 'api_shared.mw').read_text(encoding='utf8')
    updated = parse_mw(shared.replace('@1', '@2').replace('total >= len(items)', 'total > len(items)'))
    client = parse_mw(catalog.replace('@1', '@2'))
    req = dict(cmd='blueprint_preview', branch='main', expected_rev=2, request_id='upgrade',
               source_lock_id=state['lock_id'], token=token('user_write').model_dump(),
               docs=[updated, client], roots=['demo.media'])
    with pytest.raises(MeanwhileError, match='Total'):
        engine.blueprint('test', req)
    assert state == engine.blueprint('test', dict(cmd='blueprint_state', branch='main'))
    engine.close_all()
