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
            return d.read('TravelLog', investigator=r)[0]

        def tap(pattern='首尾'):
            d.act('RunTapTest', investigator=r, pattern=pattern)
            row, = d.read('LastHydrophoneReading', investigator=r)
            assert row['sealed_pipe'] == '0000'
            return row['tide'], row['open_pipe']

        for view in ('TravelLog', 'LastHydrophoneReading', 'ShoreStationReceipt'):
            assert not d.read(view, investigator=r)
        d.act('RunTapTest', investigator=r, pattern='首尾', reject=True)
        d.act('Start', author=True, investigator=r, name='乔知屿')
        check, = d.act('InspectSled', investigator=r, check_id='sled1')
        assert check['success'] == (1 <= check['roll'] <= check['target'] == 55)
        assert log()['onboard_fuel'] == 6 + check['success']
        d.act('InspectSled', investigator=r, check_id='sled2', reject=True)
        d.act('PlaceFuelCache', investigator=r, cache_route=cache, reject=True)
        assert tap() == ('落', '0110')
        d.act('RaiseCages', investigator=r, hoist_choice='西笼', reject=True)
        d.act('PlaceFuelCache', investigator=r, cache_route=cache)
        assert tap() == ('低', '0000')
        d.act('Evacuate', investigator=r, evacuation_route='雪车', reject=True)
        d.act('RaiseCages', investigator=r, hoist_choice='西笼')
        assert log()['a_wei'] == '归队'
        assert tap() == ('涨', '1001')
        assert tap() == ('高', '0000')
        d.act('ManageBorehole', investigator=r, operation='取芯', reject=True)
        assert tap('前双') == ('落', '0011')
        tap()
        tap()
        d.act('ManageBorehole', investigator=r, operation='取芯')
        assert log()['coring_watch'] == 9 and log()['local_tide'] == '低'
        d.act('Evacuate', investigator=r, evacuation_route='低桥', reject=True)
        tap()
        tap()
        assert log()['watch'] == 12
        d.act('Evacuate', investigator=r, evacuation_route='低桥', reject=True)
        if cache == '低桥':
            d.act('Evacuate', investigator=r, evacuation_route='高坡', reject=True)
            tap()
            assert tap() == ('落', '0110')
            assert log()['watch'] == 14 and log()['local_tide'] == '低'
        d.act('Evacuate', investigator=r, evacuation_route=cache)
        end, = d.read('ShoreStationReceipt', investigator=r)
        assert end['fuel_recovered'] == 2 and '排除' in end['evidence']
        assert ('活芯' if cache == '高坡' else '切片') in end['research']
        assert log()['onboard_fuel'] == check['success'] + (cache == '低桥')
        d.act('Evacuate', investigator=r, evacuation_route='雪车', reject=True)
        d.act('RunTapTest', investigator=r, pattern='前双', reject=True)


def test_blueice_late_double_lift_and_emergency_pickup():
    with ephemeral_server() as server:
        d = Desk(server, 'blueice', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='乔知屿')
        d.act('RunTapTest', investigator=r, pattern='首尾')
        d.act('PlaceFuelCache', investigator=r, cache_route='低桥')
        for _ in range(4):
            d.act('RunTapTest', investigator=r, pattern='前双')
        d.act('RaiseCages', investigator=r, hoist_choice='双吊')
        for _ in range(2):
            d.act('RunTapTest', investigator=r, pattern='首尾')
        d.act('ManageBorehole', investigator=r, operation='取芯')
        for _ in range(4):
            d.act('RunTapTest', investigator=r, pattern='首尾')
        state, = d.read('TravelLog', investigator=r)
        assert state['onboard_fuel'] == 0 and state['a_wei'] == '失温' and state['low_bridge_fuel_cost'] == 3
        d.act('Evacuate', investigator=r, evacuation_route='低桥', reject=True)
        d.act('Evacuate', investigator=r, evacuation_route='雪车')
        end, = d.read('ShoreStationReceipt', investigator=r)
        assert '冻伤' in end['personnel'] and '卸压' in end['research'] and '停工' in end['evidence']
