"""冰盖下的潮汐：同一条测线，两处回程缓存。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


@pytest.mark.parametrize('cache', ['高坡', '低桥'])
def test_blueice_return_with_core(cache):
    with ephemeral_server() as server:
        d = Desk(server, 'blueice', 'investigator')
        r = ref('investigator')

        def log():
            return d.read('行车簿', 调查员=r)[0]

        def tap(pattern='首尾'):
            d.act('敲测', 调查员=r, 拍型=pattern)
            row, = d.read('末次水听', 调查员=r)
            assert row['盲管'] == '0000'
            return row['潮'], row['通管']

        for view in ('行车簿', '末次水听', '岸站回执'):
            assert not d.read(view, 调查员=r)
        d.act('敲测', 调查员=r, 拍型='首尾', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='乔知屿')
        check, = d.act('查橇', 调查员=r, 单号='sled1')
        assert check['成功'] == (1 <= check['点数'] <= check['目标'] == 55)
        assert log()['随车油'] == 6 + check['成功']
        d.act('查橇', 调查员=r, 单号='sled2', reject=True)
        d.act('布仓', 调查员=r, 存放=cache, reject=True)
        assert tap() == ('落', '0110')
        d.act('起笼', 调查员=r, 选择='西笼', reject=True)
        d.act('布仓', 调查员=r, 存放=cache)
        assert tap() == ('低', '0000')
        d.act('撤离', 调查员=r, 走法='雪车', reject=True)
        d.act('起笼', 调查员=r, 选择='西笼')
        assert log()['阿苇'] == '归队'
        assert tap() == ('涨', '1001')
        assert tap() == ('高', '0000')
        d.act('处置钻孔', 调查员=r, 决策='取芯', reject=True)
        assert tap('前双') == ('落', '0011')
        tap()
        tap()
        d.act('处置钻孔', 调查员=r, 决策='取芯')
        assert log()['取芯更'] == 9 and log()['当地潮'] == '低'
        d.act('撤离', 调查员=r, 走法='低桥', reject=True)
        tap()
        tap()
        assert log()['更'] == 12
        d.act('撤离', 调查员=r, 走法='低桥', reject=True)
        if cache == '低桥':
            d.act('撤离', 调查员=r, 走法='高坡', reject=True)
            tap()
            assert tap() == ('落', '0110')
            assert log()['更'] == 14 and log()['当地潮'] == '低'
        d.act('撤离', 调查员=r, 走法=cache)
        end, = d.read('岸站回执', 调查员=r)
        assert end['取回'] == 2 and '排除' in end['证据']
        assert ('活芯' if cache == '高坡' else '切片') in end['科研']
        assert log()['随车油'] == check['成功'] + (cache == '低桥')
        d.act('撤离', 调查员=r, 走法='雪车', reject=True)
        d.act('敲测', 调查员=r, 拍型='前双', reject=True)


def test_blueice_late_double_lift_and_emergency_pickup():
    with ephemeral_server() as server:
        d = Desk(server, 'blueice', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='乔知屿')
        d.act('敲测', 调查员=r, 拍型='首尾')
        d.act('布仓', 调查员=r, 存放='低桥')
        for _ in range(4):
            d.act('敲测', 调查员=r, 拍型='前双')
        d.act('起笼', 调查员=r, 选择='双吊')
        for _ in range(2):
            d.act('敲测', 调查员=r, 拍型='首尾')
        d.act('处置钻孔', 调查员=r, 决策='取芯')
        for _ in range(4):
            d.act('敲测', 调查员=r, 拍型='首尾')
        state, = d.read('行车簿', 调查员=r)
        assert state['随车油'] == 0 and state['阿苇'] == '失温' and state['低桥耗油'] == 3
        d.act('撤离', 调查员=r, 走法='低桥', reject=True)
        d.act('撤离', 调查员=r, 走法='雪车')
        end, = d.read('岸站回执', 调查员=r)
        assert '冻伤' in end['人员'] and '卸压' in end['科研'] and '停工' in end['证据']
