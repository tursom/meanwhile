"""车票背面的国境：压线换车、签名与孔位。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def rub(d, serial):
    before, = d.read('StationClock', investigator=R)
    roll, = d.act('TakeRubbing', investigator=R, check_id=serial)
    after, = d.read('StationClock', investigator=R)
    assert roll['target'] == 55 and 1 <= roll['roll'] <= 100
    assert roll['success'] == (roll['roll'] <= 55) and after['rubbing_text']
    elapsed = (after['hour'] - before['hour']) * 60 + after['minute'] - before['minute']
    assert elapsed == (2 if roll['success'] else 4)


@pytest.mark.parametrize(('stamp', 'train', 'hole'), [('齿印', '穿岭', 1), ('帆印', '浮桥', 2)])
def test_two_names_catch_the_connection_even_on_failed_rubbings(stamp, train, hole):
    with ephemeral_server() as server:
        d = Desk(server, 'timetable', 'investigator')
        assert all(not d.read(v, investigator=R) for v in ('StationClock', 'TicketBack', 'BoundaryBulletin'))
        d.act('TakeRubbing', investigator=R, check_id='zero', reject=True)
        d.act('Start', author=True, investigator=R, name='黎涟初')
        d.act('PassExitGate', investigator=R, stamp=stamp, reject=True)
        rub(d, 'wind')
        d.act('SettleBoundary', investigator=R, hole_number=1, reject=True)
        d.act('PassExitGate', investigator=R, stamp=stamp)
        rub(d, 'falls')
        d.act('ClearPassenger', investigator=R, traveler='桓荞', method='明签')
        d.act('ClearPassenger', investigator=R, traveler='桓荞', method='封签', reject=True)
        d.act('ChangeLines', investigator=R, train='运盐', reject=True)
        d.act('ClearPassenger', investigator=R, traveler='铃陌', method='明签')
        rub(d, 'port')
        d.act('ChangeLines', investigator=R, train='浮桥' if train == '穿岭' else '穿岭', reject=True)
        d.act('ChangeLines', investigator=R, train=train)
        rub(d, 'island')
        if train == '浮桥':
            if d.read('StationClock', investigator=R)[0]['minute'] == 58:
                d.act('TestHole', investigator=R, hole_number=hole)
            clock, = d.read('StationClock', investigator=R)
            assert (clock['hour'], clock['minute']) == (7, 0)
        assert d.read('StationClock', investigator=R)[0]['notice'] == '双孔'
        d.act('SettleBoundary', investigator=R, hole_number=0, reject=True)
        d.act('SettleBoundary', investigator=R, hole_number=hole)
        end, = d.read('BoundaryBulletin', investigator=R)
        assert (end['main_gate'], end['secondary_gate']) == ('井台', '旧渡') and '两人' in end['passenger_stubs']
        d.act('SettleBoundary', investigator=R, hole_number=hole, reject=True)
        d.act('TestHole', investigator=R, hole_number=1, reject=True)
        assert len(d.read('rules.investigation.CheckHistory', investigator=R)) == 4


@pytest.mark.parametrize('late', [False, True])
def test_sealed_pilot_or_missed_connection_forces_salt_train(late):
    with ephemeral_server() as server:
        d = Desk(server, 'timetable', 'investigator')
        d.act('Start', author=True, investigator=R, name='黎涟初')
        rub(d, 'wind')
        if late:
            for _ in range(2):
                sample, = d.act('TestHole', investigator=R, hole_number=6)
                assert sample['water_trace'] == '盐场'
            d.act('TestHole', investigator=R, hole_number=6, reject=True)
        d.act('PassExitGate', investigator=R, stamp='帆印')
        rub(d, 'falls')
        d.act('ClearPassenger', investigator=R, traveler='铃陌', method='明签' if late else '封签')
        d.act('ClearPassenger', investigator=R, traveler='桓荞', method='明签')
        ticket, = d.read('TicketBack', investigator=R)
        assert ticket['connection_time'] == ('06:44' if late else '06:30')
        rub(d, 'port')
        d.act('ChangeLines', investigator=R, train='浮桥', reject=True)
        d.act('ChangeLines', investigator=R, train='运盐')
        rub(d, 'island')
        assert d.read('StationClock', investigator=R)[0]['notice'] == '单孔或破版'
        sample, = d.act('TestHole', investigator=R, hole_number=3)
        assert sample['water_trace'] == ('旧渡' if late else '井台')
        d.act('SettleBoundary', investigator=R, hole_number=0 if late else 3)
        end, = d.read('BoundaryBulletin', investigator=R)
        assert end['secondary_gate'] == '无'
        if late:
            assert end['operation'] == '破版' and '盐风埋井' in end['well_and_ferry']
        else:
            assert end['main_gate'] == '井台' and '铃陌自由' in end['passenger_stubs']
