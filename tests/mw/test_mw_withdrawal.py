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
    switches = {PACK + 'WithdrawalSettings': dict(consumerEnabled=value(True), businessEnabled=value(False))}
    entities = {
        'site': {**switches, PACK + 'FeePolicy': dict(deductFromAmount=value(True), roundingOffset=value(50)),
                 PACK + 'SettlementPeriod': dict(seconds=value(60))},
        'shop': {**switches, PACK + 'Merchant': dict(platform=node('site'))},
        'other_shop': {PACK + 'Merchant': dict(platform=node('site'))},
        'sales': {PACK + 'BusinessModule': dict(platform=node('site'))},
        'auditor_1': {PACK + 'Reviewer': dict(merchant=node('shop'))},
        'auditor_2': {PACK + 'Reviewer': dict(merchant=node('other_shop'))},
        'user': {PACK + 'VerifiedIdentity': dict(name=value('测试用户'))},
        'wallet': {PACK + 'Wallet': dict(owner=node('user'), merchant=node('shop'), accountType=value('consumer'),
                                        availableCents=value(0), frozenCents=value(0))},
    }
    jobs = server.app.state.jobs
    uid = server.call('/api/v2/me')['principal']
    imported = jobs.import_workspace(uid, ImportWorkspace(id='wd1', source='withdrawal/1', options=dict(
        docs=read_documents([SOURCE]), initial_nodes={'s': list(entities)}, initial_components={'s': entities})))

    def sync(rev, action, **args):
        return jobs.sync(uid, SyncBatch(id='wd1', source_lock=imported['source_lock'], expected_rev=rev,
                                        event_id=f'event-{rev}', commands=[command(PACK + action, **args)]))

    sale = sync(imported['revision'], 'RecordSale', saleId='sale', account=node('wallet'), module=node('sales'),
                startAt=100, amountCents=30000)
    settled = sync(sale['revision'], 'SettleSale', sale=node('sale'), now=160)
    applicant = mw_client('wd1', session='applicant')
    applicant('focus', 'operator=user', 'account=wallet')
    preview = applicant('act', 'submit', 'orderId=wd_001', 'payoutAccount=test', 'name=测试用户', 'amountCents=10000')
    assert preview['revision'] == settled['revision']
    submitted = applicant('commit')
    assert rows(submitted['horizon'], 'WithdrawalEntry') == [dict(visible=True, availableCents=20000)]
    review = mw_client('wd1', 'collab', session='review')
    review('focus', 'operator=auditor_1')
    return review, sync, applicant


def test_review_pool_payout_failure_retry_and_receipt(withdrawal):
    mw, sync, _ = withdrawal
    pool = mw('look')
    assert rows(pool, 'ReviewPool') == [dict(order='wd_001', account='wallet', amountCents=10000)]
    assert '尚未选中具体提现单' in ''.join(pool['notes'])
    assert not pool['affordances'] and not pool['lenses']

    other = mw('--session', 'other', 'focus', 'operator=auditor_2', 'order=wd_001')
    assert rows(other, 'ReviewPool') == []
    assert not other['affordances'] and not other['lenses']

    selected = mw('focus', 'order=wd_001')
    assert not selected['notes']
    assert {a['op']: a['confirm_required'] for a in selected['affordances']} == {
        PACK + 'StartPayout': False, PACK + 'RejectWithdrawal': True, PACK + 'ConfirmOfflinePayment': True}
    assert rows(selected, 'WithdrawalResult') == [
        dict(result='审核中', amountCents=10000, feeCents=100, netCents=9900)]
    footer = mw('look', human=True).partition('--- 下一步')[2]
    assert '切换视角：核验出售' in footer and '切换视角：在途代付' in footer
    assert rows(mw('lens', 'audit'), 'ReviewSales') == [dict(sale='sale', amountCents=30000, credited=True)]
    assert rows(mw('lens', 'payout'), 'PendingAttempts') == []

    detail = mw('act', 'pay', '--info')
    assert detail['available'] and detail['perm_ready'] and detail['required_perm'] == 'approve'
    assert mw('act', 'pay', 'attemptId=first', 'channel=alipay')['revision'] == pool['coordinate']['revision']
    paying = mw('commit')
    frame = paying['horizon']
    assert frame['coordinate']['caller_scope'] == 'collab'
    assert not frame['affordances']
    assert '等待外部通道回执，不可重复打款' in ''.join(frame['notes'])
    assert rows(frame, 'PendingAttempts') == [
        dict(attempt='first', order='wd_001', attemptId='first', channel='alipay', amountCents=9900)]
    assert not mw('act', 'pay', '--info')['available']
    assert unpack(mw('query', 'pool', 'statusFilter=processing')['data']) == rows(pool, 'ReviewPool')

    receipt = dict(order=node('wd_001'), actualChannel='alipay', amountCents=9900)
    sync(paying['revision'], 'RecordPayoutFailure', **receipt, attempt=node('first'), reason='已拒付')
    failed = mw('look')
    assert rows(failed, 'PendingAttempts') == []
    assert {a['alias'] for a in failed['affordances']} == {'pay', 'offline'}
    mw('act', 'pay', 'attemptId=second', 'channel=alipay')
    retry = mw('commit')
    sync(retry['revision'], 'RecordPayoutSuccess', **receipt, attempt=node('second'), transferId='paid')
    assert rows(mw('look'), 'PendingAttempts') == []
    done = mw('lens', 'entry')
    assert not done['affordances'] and not done['notes']
    assert rows(done, 'WithdrawalResult')[0]['result'] == '已打款'


@pytest.mark.parametrize('action, outcome, balance', [
    (('reject', 'reason=核验不通过'), '审核未通过', 30000),
    (('offline', 'channel=wechat', 'transferId=transfer', 'proofId='), '已打款', 20000),
])
def test_review_requires_explicit_confirmation(withdrawal, action, outcome, balance):
    mw, _, applicant = withdrawal
    selected = mw('focus', 'order=wd_001')
    revision = selected['coordinate']['revision']
    assert mw('act', *action)['revision'] == revision
    mw('commit', error='--confirm')
    assert mw('look')['coordinate']['revision'] == revision
    committed = mw('commit', '--confirm')
    assert committed['revision'] == revision + 1
    assert not committed['horizon']['affordances']
    assert rows(committed['horizon'], 'WithdrawalResult')[0]['result'] == outcome
    assert rows(applicant('look'), 'WithdrawalEntry')[0]['availableCents'] == balance
