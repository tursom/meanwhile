"""逆行子午线：同一份声册的收件人决定次站能否并救和终站播权。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


@pytest.mark.parametrize('first', ['林棹', '贝娜'])
def test_meridian_four_stations(first):
    with ephemeral_server() as server:
        d = Desk(server, 'meridian', 'investigator')
        r = ref('investigator')
        split = first == '林棹'
        for view in ('校准台', '交接簿', '尾声'):
            assert not d.read(view, 调查员=r)
        d.act('勘站', 调查员=r, 单号='early', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='郁时澜')
        chips = 3
        for chapter, dial in enumerate((8, -8, 4, -5 if split else -4), 1):
            state, = d.read('校准台', 调查员=r)
            assert state['章'] == chapter and state['银芯'] == chips and state['试次'] == 0
            assert state['余差'] == (-10 if split and chapter == 4 else -8)
            d.act('试拨', 调查员=r, 拨秒=dial, reject=True)
            check, = d.act('勘站', 调查员=r, 单号=f'visit{chapter}')
            assert 1 <= check['点数'] <= 100 and check['目标'] == 55
            assert check['成功'] == (check['点数'] <= 55)
            chips += int(check['成功'])
            d.act('勘站', 调查员=r, 单号='repeat', reject=True)
            d.act('封线', 调查员=r, 指令='断轴', reject=True)
            if chapter == 1:
                d.act('试拨', 调查员=r, 拨秒=9, reject=True)
                result, = d.act('试拨', 调查员=r, 拨秒=1)
                assert result == dict(拨秒=1, 余差=-7, 烧芯=1)
                chips -= 1
                d.act('递报', 调查员=r, 收件人=first, 稿件='声册', 并救=False, reject=True)
            result, = d.act('试拨', 调查员=r, 拨秒=dial)
            assert result['余差'] == result['烧芯'] == 0
            d.act('试拨', 调查员=r, 拨秒=dial, reject=True)
            if chapter == 4:
                break
            d.act('封线', 调查员=r, 指令='断轴', reject=True)
            who, what = ('贝娜', '时谱') if chapter == 2 else (first, '声册')
            both = chapter == 2 and split
            if chapter == 1 or (chapter == 2 and not split):
                d.act('递报', 调查员=r, 收件人=who, 稿件=what, 并救=True, reject=True)
            receipt, = d.act('递报', 调查员=r, 收件人=who, 稿件=what, 并救=both)
            chips += int(who == '贝娜') - 2 * both
            assert receipt['余芯'] == chips and receipt['发往'] == f'{who}·{what}'

        book, = d.read('交接簿', 调查员=r)
        assert book['螺湾发往'] == f'{first}·声册' and book['盟声'] == split
        assert book['赤屿结果'] == ('人港俱在' if split else '港在，人留在差中')
        assert d.read('校准台', 调查员=r)[0]['并救数'] == int(split)
        d.act('递报', 调查员=r, 收件人=first, 稿件='声册', 并救=False, reject=True)
        d.act('封线', 调查员=r, 指令='量局独播' if split else '盟声局谱', reject=True)
        order = '盟声局谱' if split else '量局独播'
        d.act('封线', 调查员=r, 指令=order)
        d.act('封线', 调查员=r, 指令='断轴', reject=True)
        d.act('勘站', 调查员=r, 单号='late', reject=True)
        assert d.read('尾声', 调查员=r)[0]['指令'] == order
        assert d.read('校准台', 调查员=r)[0]['银芯'] == chips - (2 if split else 1)
        assert len(d.read('rules.investigation.记录', 调查员=r)) == 4


def test_meridian_hand_crank_after_last_chip():
    with ephemeral_server() as server:
        d = Desk(server, 'meridian', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='郁时澜')
        for i, dial in enumerate((8, -8, 4, -4)):
            d.act('勘站', 调查员=r, 单号=f'hand{i}')
            chips = d.read('校准台', 调查员=r)[0]['银芯']
            for n in range(chips + 1):
                trial, = d.act('试拨', 调查员=r, 拨秒=1)
                assert trial['烧芯'] == int(n < chips)
            d.act('试拨', 调查员=r, 拨秒=dial)
            if i == 0:
                d.act('递报', 调查员=r, 收件人='林棹', 稿件='声册', 并救=False)
            elif i < 3:
                d.act('递报', 调查员=r, 收件人='贝娜', 稿件='时谱', 并救=True, reject=True)
                d.act('递报', 调查员=r, 收件人='贝娜', 稿件='时谱', 并救=False)
        d.act('封线', 调查员=r, 指令='盟声局谱', reject=True)
        d.act('封线', 调查员=r, 指令='断轴')
        assert d.read('尾声', 调查员=r)[0]['指令'] == '断轴'
