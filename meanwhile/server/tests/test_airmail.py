"""天空的第二枚邮戳：同招异地、倒戈窗口和空中改戳。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


PILOT = ref('investigator')


def launch(server, stop):
    d = Desk(server, 'airmail', 'investigator')
    for view in ('FlightLog', 'NavigationScale', 'ArrivalSlip'):
        assert not d.read(view, investigator=PILOT)
    d.act('InspectStampWheel', investigator=PILOT, check_id='wheel', reject=True)
    d.act('Start', author=True, investigator=PILOT, name='阮晴舸')
    d.act('HandOverMail', investigator=PILOT, mailbag_destination=stop, reject=True)
    check, = d.act('InspectStampWheel', investigator=PILOT, check_id='wheel')
    record, = d.read('rules.investigation.CheckHistory', investigator=PILOT)
    assert record['target'] == 55 and 1 <= record['roll'] == check['roll'] <= 100
    assert check['success'] == record['success'] == (record['roll'] <= 55)
    d.act('InspectStampWheel', investigator=PILOT, check_id='extra', reject=True)
    d.act('HandOverMail', investigator=PILOT, mailbag_destination=stop)
    fuel = 6 + int(check['success']) - (1 if stop == '官趸' else 2)
    assert d.read('FlightLog', investigator=PILOT)[0]['fuel_remaining'] == fuel
    return d, fuel


@pytest.mark.parametrize('stop, mark, field', [('学堂', '圆', '珠盘邮场'), ('官趸', '锤', '黑砂铸厂')])
def test_airmail_timing_and_rescue(stop, mark, field):
    with ephemeral_server() as server:
        d, fuel = launch(server, stop)
        early = stop == '学堂'
        d.act('BreakThrough', investigator=PILOT, maneuver='直穿', reject=True)
        d.act('SwitchSides', investigator=PILOT, reject=not early)
        ruler, = d.read('NavigationScale', investigator=PILOT)
        assert (ruler['straight_fuel'], ruler['right_detour_fuel']) == ((3, 1) if early else (1, 2))
        d.act('CrossGorge', investigator=PILOT, maneuver='左切')
        d.act('SwitchSides', investigator=PILOT, reject=early)
        assert d.read('NavigationScale', investigator=PILOT)[0]['right_detour_fuel'] == (2 if early else 1)
        d.act('BreakThrough', investigator=PILOT, maneuver='直穿')
        d.act('ApplyPostmark', investigator=PILOT, decision='留版', reject=True)
        d.act('MakeTestPrint', investigator=PILOT)
        log, = d.read('FlightLog', investigator=PILOT)
        assert (log['test_print'], log['printed_landmark'], log['fuel_remaining']) == (mark, field, fuel - 3)
        d.act('CircleAround', investigator=PILOT, direction='左', reject=True)
        d.act('ApplyPostmark', investigator=PILOT, decision='留版')
        end, = d.read('ArrivalSlip', investigator=PILOT)
        assert end['landing_site'] == field and '立案' in end['prosecution']
        assert ('保住' in end['shore_deed']) == early
        assert ('封存' in end['aircraft']) == (not early)
        d.act('ApplyPostmark', investigator=PILOT, decision='销版', reject=True)


def test_airmail_reproof_after_turn():
    with ephemeral_server() as server:
        d, fuel = launch(server, '官趸')
        d.act('CrossGorge', investigator=PILOT, maneuver='直穿')
        d.act('BreakThrough', investigator=PILOT, maneuver='左切')
        d.act('MakeTestPrint', investigator=PILOT)
        assert d.read('FlightLog', investigator=PILOT)[0]['test_print'] == '锤'
        d.act('CircleAround', investigator=PILOT, direction='左')
        d.act('ApplyPostmark', investigator=PILOT, decision='销版', reject=True)
        d.act('MakeTestPrint', investigator=PILOT)
        log, = d.read('FlightLog', investigator=PILOT)
        assert (log['test_print'], log['fuel_remaining']) == ('浪', fuel - 4)
        d.act('CircleAround', investigator=PILOT, direction='右', reject=log['fuel_remaining'] < 2)
        if log['fuel_remaining'] == 2:
            d.act('MakeTestPrint', investigator=PILOT)
            assert d.read('FlightLog', investigator=PILOT)[0]['fuel_remaining'] == 0
        d.act('ApplyPostmark', investigator=PILOT, decision='销版')
        end, = d.read('ArrivalSlip', investigator=PILOT)
        assert '普通邮机' in end['aircraft']
        assert end['second_postmark'] == ('锤' if log['fuel_remaining'] == 2 else '浪')
        d.act('CircleAround', investigator=PILOT, direction='右', reject=True)
