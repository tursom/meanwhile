"""盐钟岛：借潮过礁与最后一次呼叫。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_saltbell_crossings_and_tug():
    with ephemeral_server() as server:
        d = Desk(server, 'saltbell', 'investigator')
        r = ref('investigator')
        for view in ('潮尺', '搜救簿', 'rules.investigation.人物', 'rules.investigation.记录'):
            assert d.read(view, 调查员=r) == []
        d.act('报时', 调查员=r, 用锤='铜锤', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='郁小满')
        check, = d.act('查钟座', 调查员=r, 单号='bellbase')
        row, = d.read('rules.investigation.记录', 调查员=r)
        assert row['项目'] == '侦查' and row['目标'] == 55 and row['扣理智'] == 0
        assert 1 <= row['点数'] == check['点数'] <= 100
        assert check['成功'] == row['成功'] == (row['点数'] <= 55)
        extra = int(check['成功'])
        d.act('查钟座', 调查员=r, 单号='again', reject=True)
        d.act('报时', 调查员=r, 用锤='铜锤')
        tide, = d.read('潮尺', 调查员=r)
        assert (tide['刻'], tide['东尺'], tide['西尺'], tide['余油']) == (2, 1, 5, 3 + extra)
        d.act('走礁道', 调查员=r, 方向='西礁', reject=True)
        d.act('走礁道', 调查员=r, 方向='东礁')
        tide, = d.read('潮尺', 调查员=r)
        assert tide['东尺'] == tide['西尺'] == 2 and tide['已接人']
        d.act('报时', 调查员=r, 用锤='停敲')
        d.act('走礁道', 调查员=r, 方向='东礁', reject=True)
        d.act('走礁道', 调查员=r, 方向='西礁')
        d.act('报位', 调查员=r)
        d.act('引航', 调查员=r, reject=True)
        d.act('报时', 调查员=r, 用锤='铁锤')
        d.act('引航', 调查员=r)
        tide, = d.read('潮尺', 调查员=r)
        assert (tide['刻'], tide['东尺'], tide['余油']) == (7, 6, extra)
        end, = d.read('搜救簿', 调查员=r)
        assert end['方式'] == '引航' and '拖轮餐桌' in end['东礁']
        d.act('报时', 调查员=r, 用锤='停敲', reject=True)
        d.act('引航', 调查员=r, reject=True)


def test_saltbell_last_tide_without_enough_fuel():
    with ephemeral_server() as server:
        d = Desk(server, 'saltbell', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='郁小满')
        d.act('报位', 调查员=r)
        for hammer in ('铜锤', '停敲', '铁锤', '停敲', '铜锤', '铁锤'):
            d.act('报时', 调查员=r, 用锤=hammer)
            tide, = d.read('潮尺', 调查员=r)
            delta = {'铜锤': -2, '铁锤': 2, '停敲': 0}[hammer]
            assert tide['东尺'] - tide['正潮'] == tide['正潮'] - tide['西尺'] == delta
        d.act('守岛', 调查员=r, reject=True)
        d.act('报时', 调查员=r, 用锤='铁锤')
        tide, = d.read('潮尺', 调查员=r)
        assert (tide['东尺'], tide['余油']) == (7, 1)
        d.act('报时', 调查员=r, 用锤='铜锤', reject=True)
        d.act('引航', 调查员=r, reject=True)
        d.act('守岛', 调查员=r)
        end, = d.read('搜救簿', 调查员=r)
        assert '小艇' in end['岛上'] and '左脚' in end['东礁']
        d.act('守岛', 调查员=r, reject=True)
