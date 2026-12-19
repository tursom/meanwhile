"""Run .mw examples through the native compiler and memory store."""
import re
from pathlib import Path

import meanwhile_v2
import msgpack
import pytest

from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.core.local import read_packs
from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.contracts import (ApplyRequest, AuthorityToken, ErrorCode, QueryRequest,
                                 ResumeRequest, ScopeGrant, StoreOptions)
from meanwhile.sdk import compile_blueprint
from meanwhile.sdk.mw import compile_mw, compile_packs, parse_mw, read_documents


ROOT = Path(__file__).resolve().parents[2]
CLOCK = 'std.time_stepped.'
BATTLE = 'demo.battle.'


def test_builtin_mw_identifiers_are_ascii():
    # A convention for shipped scripts, not a restriction on the MW language.
    text = re.compile(r"""//[^\n]*|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'""")
    for path in sorted((ROOT / 'packs').glob('*/*/*.mw')):
        if path.name != 'blueprint.mw' and not (path.parent / 'pack.toml').is_file():
            continue
        code = text.sub('', path.read_text(encoding='utf-8'))
        for lineno, line in enumerate(code.splitlines(), 1):
            assert line.isascii(), f'{path}:{lineno}: {line.strip()}'


def load_mw(path, source):
    doc = parse_mw(source, filename=str(path))
    summary = compile_mw(source, filename=str(path))
    assert summary == compile_blueprint([doc])
    return doc, summary


def workspace(doc, *dependencies, **initial):
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('test', 'memory:', StoreOptions(docs=[*dependencies, doc], **initial))
    return WorkspaceService(engine)


def node(name):
    return dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id=name)))


def number(n):
    return dict(t='int', v=n)


def token(purpose, *perms):
    return AuthorityToken(principal='tester', purpose=purpose, auth_epoch=1,
                          scope_grants={'s': ScopeGrant(perms=['read', *perms])})


def apply(service, rev, action, *, auth=None, **args):
    req = ApplyRequest(expected_rev=rev, token=auth or token('user_write', 'write'), batch={
        'request_id': f'{rev}-{action}', 'commands': [dict(scope='s', action=action, args=args)]})
    return service.apply('test', req)


def commit(service, rev, action, **args):
    result = apply(service, rev, action, **args)
    assert result['status'] == 'committed' and result['revision'] == rev + 1


def query(service, rev, name, **params):
    result = service.query('test', QueryRequest(token=token('user_query'), query=name, params=params))
    assert result['status'] == 'done' and result['complete'] and result['revision'] == rev
    return unpack_value(result['data'])


def test_math_v1_binary64_vectors_and_rollback():
    math = parse_mw((ROOT / 'packs/std/math/blueprint.mw').read_text(encoding='utf-8'))
    source = '''pack demo @1
    use std.math @1
    component Data on node { x: float }
    action Set(item: node, value: float) requires write {
        patch item:Data { x: value }
        set item:Data.x = std.math::sqrt(value)
    }
    view Read(item: node) {
        project {
            root: item:Data.x, sine: std.math::sin(1.0), log: std.math::log1p(1e-10),
            power: std.math::pow(2.5, -1.125), tiny: 5e-324,
            floor: std.math::isqrt(9223372036854775807),
            close: std.math::is_close(std.math::cos(std.math::PI / 2.0), 0.0, 0.0, 1e-15),
        }
    }'''
    compile_mw(source, dependencies=[math])
    service = workspace(parse_mw(source), math, initial_nodes={'s': ['item']})
    item = node('item')
    commit(service, 1, 'demo.Set', item=item, value=dict(t='float', v=2.0))
    with pytest.raises(MeanwhileError) as bad:
        apply(service, 2, 'demo.Set', item=item, value=dict(t='float', v=-1.0))
    assert bad.value.code == ErrorCode.SCHEMA_INVALID
    row, = query(service, 2, 'demo.Read', item=item)
    assert row.pop('floor') == 3037000499 and row.pop('close') is True
    # Exact replay fixtures, not tolerances or host libm reference calls.
    assert {k: x.hex() for k, x in row.items()} == {
        'root': '0x1.6a09e667f3bcdp+0', 'sine': '0x1.aed548f090ceep-1',
        'log': '0x1.b7cdfd9d1d693p-34', 'power': '0x1.6d45dc754ec68p-2',
        'tiny': '0x0.0000000000001p-1022',
    }


def run_clock(doc):
    link = dict(src='clock', dst='alarm', components={CLOCK + 'Wakes': {}})
    service = workspace(doc, initial_nodes={'s': ['clock', 'cancelled', 'task', 'alarm']},
                        initial_edges={'s': {'link': link}})
    clock = node('clock')

    def next_due(rev, through):
        return query(service, rev, CLOCK + 'NextDue', clock=clock, through=number(through))

    commit(service, 1, CLOCK + 'Initialize', auth=token('user_write', 'write', 'author'),
           clock=clock, now=number(10), unit=dict(t='str', v='minute'))
    commit(service, 2, CLOCK + 'Schedule', clock=clock, item=node('cancelled'), at=number(12))
    commit(service, 3, CLOCK + 'Schedule', clock=clock, item=node('task'), at=number(14))
    assert next_due(4, 11) == []
    scheduled = next_due(4, 12)
    commit(service, 4, CLOCK + 'Cancel', item=node('cancelled'))
    assert next_due(5, 12) == []
    commit(service, 5, CLOCK + 'Arm', auth=token('background_sync', 'write', 'system_sync'),
           clock=clock, item=node('alarm'), delay=number(6), message=dict(t='str', v='响铃'))
    remaining = next_due(6, 18)

    writer = token('user_write', 'write')
    result = apply(service, 6, CLOCK + 'Advance', auth=writer, clock=clock, delta=number(8))
    for at in (14, 16):
        assert result['status'] == 'suspended'
        barrier, = result['barriers']
        assert barrier['reason'] == 'checkpoint' and barrier['target_scope'] == 's'
        assert unpack_value(barrier['input_slice']) == {'at': at}
        # Neither the first boundary nor an intermediate resume publishes a revision.
        assert query(service, 6, CLOCK + 'Clock', clock=clock) == [{'now': 10}]
        assert next_due(6, 18) == remaining
        reply = dict(kind='barrier_replies', replies={barrier['task_id']: dict(t='bool', v=True)})
        result = service.resume('test', ResumeRequest(token=writer, continuation=result['continuation'],
                                                      payload=reply))

    assert result['status'] == 'committed' and result['revision'] == 7
    delivery, = result['deliveries']
    assert delivery['channel'] == 'alarm' and delivery['target_scope'] == 's'
    # NextDue alone cannot distinguish an inactive alarm from an overdue one.
    with pytest.raises(MeanwhileError) as inactive:
        apply(service, 7, CLOCK + 'Cancel', item=node('alarm'))
    assert inactive.value.code == ErrorCode.GUARD_REJECTED
    assert next_due(7, 18) == []
    return dict(scheduled=scheduled, remaining=remaining, alarm=unpack_value(delivery['payload']),
                clock=query(service, 7, CLOCK + 'Clock', clock=clock))


def test_standard_library_matches_native_batch_and_binding():
    sources = sorted(p for group in ('std', 'rpg') for p in (ROOT / 'packs' / group).iterdir()
                     if (p / 'pack.toml').is_file() or (p / 'blueprint.mw').is_file())
    docs = read_packs(ROOT / 'packs')
    standard = {d['pack']['id']: d for d in docs if d['pack']['id'].startswith('std.')}
    assert standard == {f'std.{p.name}': doc for p, doc in zip(sources, read_documents(sources), strict=True)}
    assert compile_packs(ROOT / 'packs') == compile_blueprint(docs)


def test_cross_pack_argument_order_and_short_circuit_match():
    base = parse_mw('pack demo.math @1 fn diff(z: int, a: int) -> int { return z - a }')
    source = '''pack demo.score @1
    use demo.math @1
    component Bonus on node { points: int }
    view Score(actor: node, n: int) {
        project {
            delta: demo.math::diff(n, 3),
            bonus: match { actor has Bonus => actor:Bonus.points, _ => 0 },
            rank: match { n >= 10 => "high", n > 0 => "low", _ => "none" },
        }
    }'''
    doc = parse_mw(source)
    assert compile_mw(source, dependencies=[base]) == compile_blueprint([base, doc])
    service = workspace(doc, base, initial_nodes={'s': ['plain', 'extra']}, initial_components={
        's': {'extra': {'demo.score.Bonus': {'points': number(5)}}},
    })

    def score(actor, n):
        return query(service, 1, 'demo.score.Score', actor=node(actor), n=number(n))

    assert score('plain', 10) == [dict(delta=7, bonus=0, rank='high')]
    assert score('extra', 1) == [dict(delta=-2, bonus=5, rank='low')]
    assert score('plain', 0) == [dict(delta=-3, bonus=0, rank='none')]


def test_random_transaction_binds_once_across_reactions_resume_and_replay():
    source = '''pack demo.weather @1
    component Station on node { n: int }
    event Changed(station: node, sample: int)
    action Observe(station: node, lower: int, upper: int) requires write {
        let a = random(lower, upper)
        patch station:Station { n: a }
        emit Changed { station, sample: a }
        barrier must_complete observation { a }
        let b = random(lower, upper)
        let fixed = random(a, a)
        deliver second { a, b, fixed, saved: station:Station.n }
    }
    on Changed {
        let c = random(-1000000000, 1000000000)
        deliver first { a: event.sample, c }
    }
    view Last(station: node) { project where station has Station { n: station:Station.n } }
    '''
    doc, _ = load_mw('weather.mw', source)
    assert doc['actions']['Observe']['body'][0] == dict(op='random', name='a', low='lower', high='upper')
    service = workspace(doc, initial_nodes={'s': ['station']})
    writer = token('user_write', 'write')
    station = node('station')
    cmd = dict(scope='s', action='demo.weather.Observe', args=dict(
        station=station, lower=number(-10**9), upper=number(10**9)))

    def execute(preview, replay=False):
        req = ApplyRequest(expected_rev=1, token=writer, batch=dict(
            request_id='weather-1', commands=[cmd, cmd], preview=preview))
        result = service.apply('test', req)
        heard = []
        while result['status'] == 'suspended':
            task, = result['barriers']
            heard.append(unpack_value(task['input_slice'])['a'])
            assert query(service, 1, 'demo.weather.Last', station=station) == []
            payload = dict(kind='barrier_replies', replies={task['task_id']: number(1)})
            result = service.resume('test', ResumeRequest(token=writer, payload=payload,
                                                         continuation=result['continuation']))
        assert result['revision'] == (1 if preview else 2) and result['replayed'] == replay
        rows = [unpack_value(d['payload']) for d in result['deliveries']]
        assert len(rows) == 4
        assert heard == ([] if replay else [rows[0]['a'], rows[2]['a']])
        for first, second in zip(rows[::2], rows[1::2]):
            assert first['a'] == second['a'] == second['fixed'] == second['saved']
        return rows

    sample = execute(True)
    assert query(service, 1, 'demo.weather.Last', station=station) == []
    assert sample == execute(True) == execute(False) == execute(False, replay=True)
    assert query(service, 2, 'demo.weather.Last', station=station) == [dict(n=sample[2]['a'])]
    # A fixed input, not a statistical distribution test. Reusing one key
    # throughout the transaction would collapse all six values to one.
    draws = [r[k] for r in sample for k in r if k in ('b', 'c')] + [r['a'] for r in sample[::2]]
    assert all(-10**9 <= n <= 10**9 for n in draws) and len(set(draws)) == 6


def test_random_invalid_interval_rolls_back_earlier_statements():
    source = '''pack demo.interval @1
    component Counter on node { value: int }
    action Update(item: node, low: int) requires write {
        set item:Counter.value = 100
        let offset = random(low, -1)
        set item:Counter.value = offset
    }
    view CounterValue(item: node) { project where item has Counter { value: item:Counter.value } }
    '''
    service = workspace(parse_mw(source), initial_nodes={'s': ['item']})
    with pytest.raises(MeanwhileError, match='empty draw interval') as invalid:
        apply(service, 1, 'demo.interval.Update', item=node('item'), low=number(0))
    assert invalid.value.code == ErrorCode.SCHEMA_INVALID and not invalid.value.written
    assert query(service, 1, 'demo.interval.CounterValue', item=node('item')) == []
    commit(service, 1, 'demo.interval.Update', item=node('item'), low=number(-1))
    assert query(service, 2, 'demo.interval.CounterValue', item=node('item')) == [dict(value=-1)]


def test_stepped_clock_matches_documentation():
    path = ROOT / 'docs/v2/meanwhile_language.md'
    source, = re.findall(r'^```mw\n(pack std\.time_stepped @1\n.*?)^```$',
                         path.read_text(encoding='utf8'), re.MULTILINE | re.DOTALL)
    doc, summary = load_mw(path, source)
    original = parse_mw((ROOT / 'packs/std/time_stepped/blueprint.mw').read_text(encoding='utf8'))
    # This translation deliberately preserves even the expression spelling.
    assert doc == original
    assert summary == compile_blueprint([original])
    expected = run_clock(original)
    assert expected == dict(scheduled=[dict(item=node('cancelled')['v'], at=12)],
                            remaining=[dict(item=node('task')['v'], at=14)],
                            alarm=dict(at=16, message='响铃'), clock=[dict(now=18)])
    assert run_clock(doc) == expected


@pytest.fixture
def battle():
    path = Path(__file__).with_name('fixtures') / 'battle.mw'
    doc, summary = load_mw(path, path.read_text(encoding='utf8'))
    public = {'Battle', 'Cast', 'LastStand'}
    assert set(doc['actions']) == public
    assert set(summary.ops.actions) == {BATTLE + name for name in public}
    actors = {
        'dual': {BATTLE + 'Health': dict(hp=number(10)), BATTLE + 'Warrior': dict(strength=number(3)),
                 BATTLE + 'Mage': {}},
        'fighter': {BATTLE + 'Health': dict(hp=number(8)), BATTLE + 'Warrior': dict(strength=number(2))},
    }
    return workspace(doc, initial_nodes={'s': list(actors)}, initial_components={'s': actors})


def status(service, rev, actor):
    return query(service, rev, BATTLE + 'Status', actor=node(actor))


def test_explicit_component_selects_attack_on_dual_role_actor(battle):
    dual, fighter = node('dual'), node('fighter')
    commit(battle, 1, BATTLE + 'Battle', attacker=dual, target=fighter)
    assert status(battle, 2, 'fighter') == [{'hp': 5, 'alive': True}]
    commit(battle, 2, BATTLE + 'Cast', caster=dual, victim=fighter)
    assert status(battle, 3, 'fighter') == [{'hp': 0, 'alive': False}]
    with pytest.raises(MeanwhileError) as rejected:
        apply(battle, 3, BATTLE + 'Battle', attacker=dual, target=fighter)
    assert rejected.value.code == ErrorCode.GUARD_REJECTED
    assert status(battle, 3, 'dual') == [{'hp': 10, 'alive': True}]


def test_member_guard_sees_prior_write_and_rolls_back_caller(battle):
    # LastStand sets the living attacker to zero HP before calling Warrior.Attack.
    with pytest.raises(MeanwhileError) as rejected:
        apply(battle, 1, BATTLE + 'LastStand', attacker=node('dual'), target=node('fighter'))
    assert rejected.value.code == ErrorCode.GUARD_REJECTED and rejected.value.written is False
    assert status(battle, 1, 'dual') == [{'hp': 10, 'alive': True}]
    assert status(battle, 1, 'fighter') == [{'hp': 8, 'alive': True}]


def test_missing_mage_does_not_fall_back_to_warrior(battle):
    with pytest.raises(MeanwhileError) as rejected:
        apply(battle, 1, BATTLE + 'Cast', caster=node('fighter'), victim=node('dual'))
    assert rejected.value.code == ErrorCode.GUARD_REJECTED
    assert status(battle, 1, 'dual') == [{'hp': 10, 'alive': True}]


def test_member_is_not_a_public_command(battle):
    with pytest.raises(MeanwhileError) as missing:
        apply(battle, 1, BATTLE + 'Warrior.Attack', self=node('dual'), target=node('fighter'))
    assert missing.value.code == ErrorCode.NOT_FOUND
    assert status(battle, 1, 'fighter') == [{'hp': 8, 'alive': True}]


def test_withdrawal_example_freezes_once_and_rejects_late_receipts():
    path = ROOT / 'docs/v2/examples/withdrawal.mw'
    doc, _ = load_mw(path, path.read_text(encoding='utf8'))
    pack = 'yuanyoumao.withdrawal.'
    user, wallet, merchant, platform, operator, order = map(node, ['user', 'wallet', 'shop', 'site', 'op', 'order'])

    def text(s):
        return dict(t='str', v=s)

    yes = dict(t='bool', v=True)
    switches = {pack + '提现开关': dict(C端=yes, B端=yes)}
    entities = {
        'site': {**switches, pack + '计费口径': dict(从申请额扣=yes, 舍入偏移=number(50))},
        'shop': {**switches, pack + '商户': dict(平台=platform)},
        'op': {pack + '审核岗': dict(商家=merchant)},
        'user': {pack + '实名': dict(姓名=text('测试用户'))},
        'wallet': {pack + '钱包': dict(户主=user, 商家=merchant, 端=text('C端'),
                                      可提分=number(30000), 冻结分=number(0))},
    }
    service = workspace(doc, initial_nodes={'s': list(entities)}, initial_components={'s': entities})
    ops = token('user_write', 'write', 'approve')
    sync = token('background_sync', 'write', 'system_sync')
    request = dict(申请人=user, 账户=wallet, 单号=text('order'), 账号=text('test'), 姓名=text('测试用户'))
    with pytest.raises(MeanwhileError, match='超出单笔限额') as rejected:
        apply(service, 1, pack + '提交提现', **request, 申请分=number(199))
    assert rejected.value.code == ErrorCode.GUARD_REJECTED and not rejected.value.written
    commit(service, 1, pack + '提交提现', **request, 申请分=number(10000))

    def check(rev, status):
        assert query(service, rev, pack + '申请结果页', 单=order) == [
            dict(结果=status, 申请分=10000, 手续费分=100, 实付分=9900)]
        assert query(service, rev, pack + '提现入口', 账户=wallet) == [dict(显示=True, 可提分=20000)]

    check(2, '审核中')
    payout = dict(操作人=operator, 单=order, 选定渠道=text('支付宝'))
    commit(service, 2, pack + '自动打款', auth=ops, **payout, 尝试号=text('first'))
    callback = dict(单=order, 实际渠道=text('支付宝'), 金额分=number(9900))
    failure = apply(service, 3, pack + '代付明确失败', auth=sync, **callback, 尝试=node('first'), 原因=text('已拒付'))
    assert [d['channel'] for d in failure['deliveries']] == ['通知运营']
    check(4, '审核中')
    commit(service, 4, pack + '自动打款', auth=ops, **payout, 尝试号=text('second'))
    with pytest.raises(MeanwhileError) as late:
        apply(service, 5, pack + '代付成功', auth=sync, **callback, 尝试=node('first'), 流水号=text('old'))
    assert late.value.code == ErrorCode.GUARD_REJECTED
    check(5, '审核中')
    success = apply(service, 5, pack + '代付成功', auth=sync, **callback, 尝试=node('second'), 流水号=text('ok'))
    assert [d['channel'] for d in success['deliveries']] == ['通知申请人']
    check(6, '已打款')
    assert query(service, 6, pack + '待处理尝试') == []


def test_edge_authorization_does_not_combine_parallel_grants():
    doc, _ = load_mw('grants.mw', '''pack demo.grants @1
    component 授权 on edge indexed { 有效: bool, 额度: int }
    component 归属 on node { 商家: node }
    action 分配(人: node, 店: node, 编号: str, 有效: bool, 额度: int) requires write {
        create edge from 人 to 店 as 边 id 编号
        patch 边:授权 { 有效, 额度 }
        check 边.source() == 人 and 边.target() == 店
    }
    fn 允许(人: node, 单: node, 金额: int) -> bool {
        return exists 人 -[边:授权]-> 单:归属.商家 where 边:授权.有效 and 边:授权.额度 >= 金额
    }
    view 资格(人: node, 单: node, 金额: int) { project { 可提: 允许(人, 单, 金额) } }
    action 撤销(店: node, 人: node) requires write {
        for 边 in 店 <- 授权 scan 4 limit 3 {
            check 边.source() == 人 and 边.target() == 店
            let 原额度 = 边:授权.额度
            set 边:授权.额度 = 0
            deliver revoked { 原额度 }
        }
    }''')
    operator, merchant = node('op'), node('shop')
    service = workspace(doc, initial_nodes={'s': ['op', 'shop', 'order']}, initial_components={
        's': {'order': {'demo.grants.归属': dict(商家=merchant)}}})
    for rev, (enabled, amount) in enumerate([(False, 100), (True, 20)], 1):
        commit(service, rev, 'demo.grants.分配', 人=operator, 店=merchant, 编号=dict(t='str', v=f'g{rev}'),
               有效=dict(t='bool', v=enabled), 额度=number(amount))

    def allowed(rev, amount):
        return query(service, rev, 'demo.grants.资格', 人=operator, 单=node('order'), 金额=number(amount))[0]['可提']

    assert not allowed(3, 50) and allowed(3, 20)
    result = apply(service, 3, 'demo.grants.撤销', 店=merchant, 人=operator)
    assert sorted(unpack_value(d['payload'])['原额度'] for d in result['deliveries']) == [20, 100]
    assert not allowed(4, 20)
