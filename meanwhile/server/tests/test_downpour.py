"""雨停之前：后沟渡队、守店及错过两次救援的夜班。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def power(d, *lines, reject=False):
    d.act('配电', 调查员=R, reject=reject, **{k: k in lines for k in ('厅灯', '场灯', '外播', '排泵')})


def tick(d):
    d.act('推进', 调查员=R)
    return d.read('夜班', 调查员=R)[0]


def test_downpour_bridge():
    with ephemeral_server() as server:
        d = Desk(server, 'downpour', 'investigator')
        for v in ('夜班', '雨线', '清点', 'rules.investigation.记录', 'rules.investigation.人物'):
            assert not d.read(v, 调查员=R)
        d.act('推进', 调查员=R, reject=True)
        d.act('开局', author=True, 调查员=R, 姓名='唐秋弦')
        d.act('走后沟', 调查员=R, reject=True)
        power(d, '排泵', '场灯', '外播', reject=True)
        power(d, '排泵', '外播')
        d.act('查帧', 调查员=R, 单号='rain04', reject=True)
        check, = d.act('查帧', 调查员=R, 单号='frame')
        row, = d.read('rules.investigation.记录', 调查员=R)
        assert 1 <= row['点数'] == check['点数'] <= 100 and row['目标'] == 55
        assert row['成功'] == check['成功'] == (row['点数'] <= 55)
        power(d, reject=True)
        d.act('照应', 调查员=R, 做法='领路', reject=True)
        assert tick(d)['鸣车次数可用'] == (2 if row['成功'] else 0)
        d.act('查帧', 调查员=R, 单号='again', reject=True)
        d.act('照应', 调查员=R, 做法='拷带' if row['成功'] else '翻柜')
        assert tick(d)['水位'] == 1
        d.act('照应', 调查员=R, 做法='领路')
        assert tick(d)['逼近'] == 2
        power(d)
        d.act('走后沟', 调查员=R)
        assert tick(d)['梯桥']
        d.act('走后沟', 调查员=R)
        assert tick(d)['水位'] == 2
        assert d.read('雨线', 调查员=R)[-1]['沟边'] == '水涨退回'
        power(d, '场灯', '排泵')
        d.act('照应', 调查员=R, 做法='鸣车')
        assert tick(d)['逼近'] == 2
        power(d)
        d.act('走后沟', 调查员=R)
        assert tick(d)['逼近'] == 3
        end, = d.read('清点', 调查员=R)
        assert end['收场'] == '越沟上山' and end['同队含本人'] == 9 and end['录像副本'] == row['成功']
        d.act('推进', 调查员=R, reject=True)
        power(d, '外播', reject=True)


@pytest.mark.parametrize(('plan', 'ending', 'count'), [
    (['厅灯', '排泵 外播', '场灯 外播', '', '排泵 外播', '场灯', '厅灯', '外播 排泵', None, None], '守到雨停', 9),
    (['', '', '排泵 外播', '场灯 外播', '', ''], '大厅冲垮', 6),
    ([None, '排泵'], '被扣回座位', 9),
])
def test_downpour_night_shift(plan, ending, count):
    with ephemeral_server() as server:
        d = Desk(server, 'downpour', 'investigator')
        d.act('开局', author=True, 调查员=R, 姓名='唐秋弦')
        for i, setting in enumerate(plan, 1):
            if setting is not None:
                power(d, *setting.split())
            if i == 6 and ending == '守到雨停':
                d.act('照应', 调查员=R, 做法='鸣车')
            night = tick(d)
            if i == 8:
                assert night['余电'] == 1 and not night['外播'] and not night['排泵']
                power(d, '场灯', '外播', reject=True)
        history = d.read('雨线', 调查员=R)
        end, = d.read('清点', 调查员=R)
        assert end['收场'] == ending and end['同队含本人'] == count
        if ending == '守到雨停':
            assert history[0]['杜令落帘'] and [history[i]['内引'] for i in (0, 6)] == [2, 0]
            assert history[-1]['时刻'] == '23:30' and end['尚衡'] == '带回备用钥匙'
            assert history[5]['外引'] == 4 and history[5]['逼近'] == 0
        elif ending == '大厅冲垮':
            assert history[2]['报警'] and history[-1]['水位'] == 8
            assert end['侧亭'] == '两人爬上亭顶' and end['尚衡'] == '消失在车里'
        else:
            assert history[-1]['逼近'] == 6
        d.act('照应', 调查员=R, 做法='拷带', reject=True)
