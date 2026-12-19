"""同一人两次回到门房案；铜片的去向决定下一代能交什么卷。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


@pytest.mark.parametrize('ticket,box', [('剪票', '薪匣'), ('封筒', '薪匣'), ('封筒', '帖匣')])
def test_heirloom_two_dates_one_file(ticket, box):
    with ephemeral_server() as server:
        d = Desk(server, 'heirloom', 'investigator')
        r = ref('investigator')

        def act(op, **args):
            return d.act(op, 调查员=r, **args)

        def read(view):
            row, = d.read(view, 调查员=r)
            return row

        def probe(chapter, hole, shadow):
            act('探梭', 本孔=hole)
            row = read('梭盘')
            assert row['章'] == chapter and row['影孔'] == row['缺齿'] == shadow
            assert row['现场'].startswith('1994' if chapter % 2 else '2026')
            assert read('家卷')[row['现场'].split()[1]] == row['回梭']

        for view in ('梭盘', '家卷', '复查结果'):
            assert not d.read(view, 调查员=r)
        act('探梭', 本孔=5, reject=True)
        act('开局', author=True, 姓名='蔺小满')
        act('交卷', 办法='封存', reject=True)
        act('探梭', 本孔=5, reject=True)
        check, = act('验灰', 单号='ash')
        record = read('rules.investigation.记录')
        assert 1 <= record['点数'] == check['点数'] <= 100
        assert record['目标'] == 55 and check['成功'] == (record['点数'] <= 55)
        pieces = 2 + int(check['成功'])
        act('验灰', 单号='again', reject=True)
        act('探梭', 本孔=0, reject=True)
        act('探梭', 本孔=1)
        assert read('梭盘')['影孔'] == 3 and not read('家卷')['门房']
        act('收筒', 办法=ticket, reject=True)
        probe(1, 5, 1)
        act('探梭', 本孔=1)
        assert read('梭盘')['隔片'] == pieces and '四下铃' in read('家卷')['门房']
        act('收筒', 办法=ticket)
        price = 0 if ticket == '剪票' else 2
        assert read('家卷')['开薪匣耗片'] == price
        act('立约', 副联='焚联', reject=True)
        probe(2, 6, 4)
        act('拆匣', 选择=box)
        left = pieces - int(ticket == '剪票') - (price if box == '薪匣' else 0)
        assert read('梭盘')['隔片'] == left
        act('拆匣', 选择=box, reject=True)
        probe(3, 4, 6)
        if not left:
            act('立约', 副联='存联', reject=True)
        act('立约', 副联='存联' if box == '帖匣' else '焚联')
        act('交卷', 办法='具名', reject=True)
        probe(4, 4, 2)
        if box == '帖匣':
            act('交卷', 办法='实证复核', reject=True)
            act('交卷', 办法='退经')
            assert read('梭盘')['隔片'] == left - 2
            assert '晚安' in read('复查结果')['两家']
        else:
            act('交卷', 办法='退经', reject=True)
            if ticket == '剪票':
                assert read('家卷')['实证'] == 2
                act('交卷', 办法='实证复核')
                assert '补发抚恤' in read('复查结果')['四工']
            else:
                act('交卷', 办法='实证复核', reject=True)
                act('交卷', 办法='具名')
                assert '另案' in read('复查结果')['追查']
        act('交卷', 办法='封存', reject=True)
        act('探梭', 本孔=1, reject=True)
