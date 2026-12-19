"""天空的第二枚邮戳：同招异地、倒戈窗口和空中改戳。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


PILOT = ref('investigator')


def launch(server, stop):
    d = Desk(server, 'airmail', 'investigator')
    for view in ('飞行簿', '领航尺', '到达联'):
        assert not d.read(view, 调查员=PILOT)
    d.act('查轮', 调查员=PILOT, 单号='wheel', reject=True)
    d.act('开局', author=True, 调查员=PILOT, 姓名='阮晴舸')
    d.act('交邮', 调查员=PILOT, 收袋处=stop, reject=True)
    check, = d.act('查轮', 调查员=PILOT, 单号='wheel')
    record, = d.read('rules.investigation.记录', 调查员=PILOT)
    assert record['目标'] == 55 and 1 <= record['点数'] == check['点数'] <= 100
    assert check['成功'] == record['成功'] == (record['点数'] <= 55)
    d.act('查轮', 调查员=PILOT, 单号='extra', reject=True)
    d.act('交邮', 调查员=PILOT, 收袋处=stop)
    fuel = 6 + int(check['成功']) - (1 if stop == '官趸' else 2)
    assert d.read('飞行簿', 调查员=PILOT)[0]['余油'] == fuel
    return d, fuel


@pytest.mark.parametrize('stop, mark, field', [('学堂', '圆', '珠盘邮场'), ('官趸', '锤', '黑砂铸厂')])
def test_airmail_timing_and_rescue(stop, mark, field):
    with ephemeral_server() as server:
        d, fuel = launch(server, stop)
        early = stop == '学堂'
        d.act('突围', 调查员=PILOT, 机动='直穿', reject=True)
        d.act('倒戈', 调查员=PILOT, reject=not early)
        ruler, = d.read('领航尺', 调查员=PILOT)
        assert (ruler['直穿油'], ruler['右绕油']) == ((3, 1) if early else (1, 2))
        d.act('穿峡', 调查员=PILOT, 机动='左切')
        d.act('倒戈', 调查员=PILOT, reject=early)
        assert d.read('领航尺', 调查员=PILOT)[0]['右绕油'] == (2 if early else 1)
        d.act('突围', 调查员=PILOT, 机动='直穿')
        d.act('落戳', 调查员=PILOT, 处置='留版', reject=True)
        d.act('垫纸', 调查员=PILOT)
        log, = d.read('飞行簿', 调查员=PILOT)
        assert (log['试印'], log['纸上地标'], log['余油']) == (mark, field, fuel - 3)
        d.act('盘旋', 调查员=PILOT, 方向='左', reject=True)
        d.act('落戳', 调查员=PILOT, 处置='留版')
        end, = d.read('到达联', 调查员=PILOT)
        assert end['落点'] == field and '立案' in end['追诉']
        assert ('保住' in end['滩契']) == early
        assert ('封存' in end['飞机']) == (not early)
        d.act('落戳', 调查员=PILOT, 处置='销版', reject=True)


def test_airmail_reproof_after_turn():
    with ephemeral_server() as server:
        d, fuel = launch(server, '官趸')
        d.act('穿峡', 调查员=PILOT, 机动='直穿')
        d.act('突围', 调查员=PILOT, 机动='左切')
        d.act('垫纸', 调查员=PILOT)
        assert d.read('飞行簿', 调查员=PILOT)[0]['试印'] == '锤'
        d.act('盘旋', 调查员=PILOT, 方向='左')
        d.act('落戳', 调查员=PILOT, 处置='销版', reject=True)
        d.act('垫纸', 调查员=PILOT)
        log, = d.read('飞行簿', 调查员=PILOT)
        assert (log['试印'], log['余油']) == ('浪', fuel - 4)
        d.act('盘旋', 调查员=PILOT, 方向='右', reject=log['余油'] < 2)
        if log['余油'] == 2:
            d.act('垫纸', 调查员=PILOT)
            assert d.read('飞行簿', 调查员=PILOT)[0]['余油'] == 0
        d.act('落戳', 调查员=PILOT, 处置='销版')
        end, = d.read('到达联', 调查员=PILOT)
        assert '普通邮机' in end['飞机']
        assert end['第二戳'] == ('锤' if log['余油'] == 2 else '浪')
        d.act('盘旋', 调查员=PILOT, 方向='右', reject=True)
