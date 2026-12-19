"""多出来的绳结：换伴、倒序和重排留下不同的记忆账。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def arrange(d, order, listener, reject=False):
    d.act('试排', 调查员=R, 头=order[0], 中=order[1], 尾=order[2], 旁听=listener, reject=reject)


def test_ropeway_pairing_and_return():
    with ephemeral_server() as server:
        d = Desk(server, 'ropeway', 'investigator')
        for view in ('绳台', '蜡纸', '山下'):
            assert not d.read(view, 调查员=R)
        arrange(d, '红蓝黄', '蓝', reject=True)
        d.act('开局', author=True, 调查员=R, 姓名='贺遥川')
        check, = d.act('辨绳标', 调查员=R, 单号='label1')
        assert check['目标'] == 55 and check['成功'] == (check['点数'] <= 55)
        assert ('第二格白' in d.read('绳台', 调查员=R)[0]['绳标']) == check['成功']
        d.act('辨绳标', 调查员=R, 单号='label2', reject=True)
        arrange(d, '红红黄', '黄', reject=True)
        arrange(d, '红蓝黄', '黄')
        d.act('应名', 调查员=R, reject=True)
        arrange(d, '红蓝黄', '蓝')
        d.act('应名', 调查员=R, reject=True)
        arrange(d, '黄蓝红', '蓝')
        arrange(d, '红蓝黄', '红')
        arrange(d, '红蓝黄', '黄')
        log = d.read('蜡纸', 调查员=R)
        assert [(p['结数'], p['白结位'], p['记得四人'], p['只记三人']) for p in log] == [
            (4, '二', '红', '蓝'), (5, '二、四', '红', '黄'), (5, '二、四', '黄', '红'),
            (4, '三', '蓝', '黄'), (4, '二', '红', '蓝')]
        assert len({p['擦掉'] for p in log}) == 5
        arrange(d, '红黄蓝', '蓝', reject=True)
        d.act('应名', 调查员=R)
        end, = d.read('山下', 调查员=R)
        assert end['结果'] == '四人下山' and '见你' in end['余波']
        d.act('应名', 调查员=R, reject=True)
        d.act('撤队', 调查员=R, reject=True)


def test_ropeway_leave_with_a_name():
    with ephemeral_server() as server:
        d = Desk(server, 'ropeway', 'investigator')
        d.act('开局', author=True, 调查员=R, 姓名='贺遥川')
        d.act('撤队', 调查员=R, reject=True)
        arrange(d, '黄红蓝', '红')
        d.act('撤队', 调查员=R)
        assert '崔翎' in d.read('山下', 调查员=R)[0]['余波']
        arrange(d, '红黄蓝', '蓝', reject=True)
        d.act('辨绳标', 调查员=R, 单号='late', reject=True)
        assert d.read('绳台', 调查员=R)[0]['余次'] == 4
