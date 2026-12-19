"""雾线以北：答的是追迹前方的台，不是吊篮所在的台。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def start(server):
    d = Desk(server, 'fogline', 'investigator')
    assert not d.read('MountainPatrolPanel', investigator=R) and not d.read('Daybreak', investigator=R)
    d.act('CalibrateReceiver', investigator=R, check_id='fogtune', reject=True)
    d.act('Start', author=True, investigator=R, name='郁听松')
    check, = d.act('CalibrateReceiver', investigator=R, check_id='fogtune')
    row, = d.read('rules.investigation.CheckHistory', investigator=R)
    assert row['target'] == 55 and 1 <= row['roll'] == check['roll'] <= 100
    assert row['success'] == check['success'] == (row['roll'] <= 55)
    assert d.read('MountainPatrolPanel', investigator=R)[0]['indicator_light'] == (4 if row['success'] else 0)
    d.act('CalibrateReceiver', investigator=R, check_id='again', reject=True)
    return d


@pytest.mark.parametrize('route,safe', [('风脊', True), ('雪窖', False)])
def test_fogline_two_voices(route, safe):
    with ephemeral_server() as server:
        d = start(server)
        d.act('Evacuate', investigator=R, destination=route, reject=True)
        d.act('OperateWinch', investigator=R, operation='收索', reply_frequency=6, reject=True)
        for job, band, basket, track in [('接人', 4, 1, 0), ('收索', 0, 2, 1), ('收索', 0, 3, 2),
                                         ('接人', 5, 3, 2), ('收索', 0, 4, 3), ('收索', 0, 5, 4)]:
            beat, = d.act('OperateWinch', investigator=R, operation=job, reply_frequency=band)
            assert (beat['new_basket_station'], beat['new_pursuer_station']) == (basket, track)
            if job == '接人':
                d.act('OperateWinch', investigator=R, operation=job, reply_frequency=band, reject=True)
        panel, = d.read('MountainPatrolPanel', investigator=R)
        assert panel['transmission_count'] == 2 and panel['cen_dong'] == panel['wu_zhao'] == '登篮'
        assert not d.read('Daybreak', investigator=R)
        d.act('Evacuate', investigator=R, destination=route)
        end, = d.read('Daybreak', investigator=R)
        assert end['destination'] == route and (end['cellar_occupants'] == '六人平安') == safe
        d.act('Evacuate', investigator=R, destination='风脊', reject=True)


def test_fogline_wrong_band_catches_basket():
    with ephemeral_server() as server:
        d = start(server)
        d.act('OperateWinch', investigator=R, operation='收索', reply_frequency=0)
        d.act('OperateWinch', investigator=R, operation='接人', reply_frequency=1, reject=True)
        d.act('OperateWinch', investigator=R, operation='收索', reply_frequency=0)
        beat, = d.act('OperateWinch', investigator=R, operation='接人', reply_frequency=3)
        assert beat['new_pursuer_station'] == beat['new_basket_station'] == 3 and beat['updated_transmission_count'] == 1
        end, = d.read('Daybreak', investigator=R)
        assert end['destination'] == '被追上' and end['cellar_occupants'] == '六人平安'
        d.act('OperateWinch', investigator=R, operation='收索', reply_frequency=2, reject=True)
