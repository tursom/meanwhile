"""Exercise the withdrawal guide through mw; only the trusted adapter sends receipts."""
import pytest

from meanwhile.sdk.mw import read_documents
from meanwhile.server.jobs import ImportWorkspace, SyncBatch
from meanwhile.server.testing_story import ROOT, command, node, unpack, value


SOURCE = ROOT / 'docs/v2/examples/withdrawal.mw'
PACK = 'yuanyoumao.withdrawal.'


def rows(frame, name):
    view, = [v for v in frame['views'] if v['op'] == PACK + name]
    assert view['complete'] and not view['degraded']
    return unpack(view['data'])


@pytest.fixture
def withdrawal(server, mw_client):
    switches = {PACK + '提现开关': dict(C端=value(True), B端=value(False))}
    entities = {
        'site': {**switches, PACK + '计费口径': dict(从申请额扣=value(True), 舍入偏移=value(50)),
                 PACK + '账期': dict(秒数=value(60))},
        'shop': {**switches, PACK + '商户': dict(平台=node('site'))},
        'other_shop': {PACK + '商户': dict(平台=node('site'))},
        'sales': {PACK + '业务模块': dict(平台=node('site'))},
        'auditor_1': {PACK + '审核岗': dict(商家=node('shop'))},
        'auditor_2': {PACK + '审核岗': dict(商家=node('other_shop'))},
        'user': {PACK + '实名': dict(姓名=value('测试用户'))},
        'wallet': {PACK + '钱包': dict(户主=node('user'), 商家=node('shop'), 端=value('C端'),
                                     可提分=value(0), 冻结分=value(0))},
    }
    jobs = server.app.state.jobs
    uid = server.call('/api/v2/me')['principal']
    imported = jobs.import_workspace(uid, ImportWorkspace(id='wd1', source='withdrawal/1', options=dict(
        docs=read_documents([SOURCE]), initial_nodes={'s': list(entities)}, initial_components={'s': entities})))

    def sync(rev, action, **args):
        return jobs.sync(uid, SyncBatch(id='wd1', source_lock=imported['source_lock'], expected_rev=rev,
                                        event_id=f'event-{rev}', commands=[command(PACK + action, **args)]))

    sale = sync(imported['revision'], '登记收益', 收益号='sale', 账户=node('wallet'), 模块=node('sales'),
                起算秒=100, 金额分=30000)
    settled = sync(sale['revision'], '结算收益', 收益=node('sale'), 当前秒=160)
    applicant = mw_client('wd1', session='applicant')
    applicant('focus', '操作人=user', '账户=wallet')
    preview = applicant('act', 'submit', '单号=wd_001', '账号=test', '姓名=测试用户', '申请分=10000')
    assert preview['revision'] == settled['revision']
    submitted = applicant('commit')
    assert rows(submitted['horizon'], '提现入口') == [dict(显示=True, 可提分=20000)]
    review = mw_client('wd1', 'collab', session='review')
    review('focus', '操作人=auditor_1')
    return review, sync, applicant


def test_review_pool_payout_failure_retry_and_receipt(withdrawal):
    mw, sync, _ = withdrawal
    pool = mw('look')
    assert rows(pool, '审核池') == [dict(单='wd_001', 账户='wallet', 申请分=10000)]
    assert '尚未选中具体提现单' in ''.join(pool['notes'])
    assert not pool['affordances'] and not pool['lenses']

    other = mw('--session', 'other', 'focus', '操作人=auditor_2', '单=wd_001')
    assert rows(other, '审核池') == []
    assert not other['affordances'] and not other['lenses']

    selected = mw('focus', '单=wd_001')
    assert not selected['notes']
    assert {a['op']: a['confirm_required'] for a in selected['affordances']} == {
        PACK + '自动打款': False, PACK + '驳回': True, PACK + '确认线下已付': True}
    assert rows(selected, '申请结果页') == [dict(结果='审核中', 申请分=10000, 手续费分=100, 实付分=9900)]
    footer = mw('look', human=True).partition('--- 下一步')[2]
    assert '切换视角：核验出售' in footer and '切换视角：在途代付' in footer
    assert rows(mw('lens', 'audit'), '核验出售') == [dict(收益='sale', 金额分=30000, 已入账=True)]
    assert rows(mw('lens', 'payout'), '待处理尝试') == []

    detail = mw('act', 'pay', '--info')
    assert detail['available'] and detail['perm_ready'] and detail['required_perm'] == 'approve'
    assert mw('act', 'pay', '尝试号=first', '选定渠道=支付宝')['revision'] == pool['coordinate']['revision']
    paying = mw('commit')
    frame = paying['horizon']
    assert frame['coordinate']['caller_scope'] == 'collab'
    assert not frame['affordances']
    assert '等待外部通道回执，不可重复打款' in ''.join(frame['notes'])
    assert rows(frame, '待处理尝试') == [dict(尝试='first', 单='wd_001', 尝试号='first', 选定渠道='支付宝', 金额分=9900)]
    assert not mw('act', 'pay', '--info')['available']
    assert unpack(mw('query', 'pool', '进度值=打款中')['data']) == rows(pool, '审核池')

    receipt = dict(单=node('wd_001'), 实际渠道='支付宝', 金额分=9900)
    sync(paying['revision'], '代付明确失败', **receipt, 尝试=node('first'), 原因='已拒付')
    failed = mw('look')
    assert rows(failed, '待处理尝试') == []
    assert {a['alias'] for a in failed['affordances']} == {'pay', 'offline'}
    mw('act', 'pay', '尝试号=second', '选定渠道=支付宝')
    retry = mw('commit')
    sync(retry['revision'], '代付成功', **receipt, 尝试=node('second'), 流水号='paid')
    assert rows(mw('look'), '待处理尝试') == []
    done = mw('lens', 'entry')
    assert not done['affordances'] and not done['notes']
    assert rows(done, '申请结果页')[0]['结果'] == '已打款'


@pytest.mark.parametrize('action, outcome, balance', [
    (('reject', '原因=核验不通过'), '审核未通过', 30000),
    (('offline', '选定渠道=微信', '流水号=transfer', '凭据号='), '已打款', 20000),
])
def test_review_requires_explicit_confirmation(withdrawal, action, outcome, balance):
    mw, _, applicant = withdrawal
    selected = mw('focus', '单=wd_001')
    revision = selected['coordinate']['revision']
    assert mw('act', *action)['revision'] == revision
    mw('commit', error='--confirm')
    assert mw('look')['coordinate']['revision'] == revision
    committed = mw('commit', '--confirm')
    assert committed['revision'] == revision + 1
    assert not committed['horizon']['affordances']
    assert rows(committed['horizon'], '申请结果页')[0]['结果'] == outcome
    assert rows(applicant('look'), '提现入口')[0]['可提分'] == balance
