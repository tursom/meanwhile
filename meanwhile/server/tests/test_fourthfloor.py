"""四楼不存在：同班异路、跨班复测、值夜与分梯接人。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def walk(d, side, how):
    d.act('TakeStairs', investigator=R, stairwell=side, method=how, mark_text='燕尾')
    return d.read('MovementLog', investigator=R)[-1]


def test_fourthfloor_routes_and_watch():
    with ephemeral_server() as server:
        d = Desk(server, 'fourthfloor', 'investigator')
        for view in ('BuildingStatus', 'MovementLog', 'HandoverNotes'):
            assert not d.read(view, investigator=R)
        d.act('StayPut', investigator=R, stay_mode='睡觉', reject=True)
        d.act('Start', author=True, investigator=R, name='蔺岑')
        d.act('InspectFormAgainstLight', investigator=R, check_id='n15', reject=True)
        check, = d.act('InspectFormAgainstLight', investigator=R, check_id='fold')
        assert check['target'] == 55 and (check['roll'] <= 55) == check['success']
        assert d.read('BuildingStatus', investigator=R)[0]['has_checkout_slip'] == check['success']
        d.act('InspectFormAgainstLight', investigator=R, check_id='twice', reject=True)
        d.act('SetUpWatch', investigator=R, camera='西', qiao_zhen='自查', shi_ping='自查')
        assert walk(d, '西', '量梯')['step_count'] == 18
        d.act('StayPut', investigator=R, stay_mode='睡觉')
        assert walk(d, '东', '标门')['door'] == '402'
        assert walk(d, '西', '量梯')['step_count'] == 18
        a, b, c, last = d.read('HandoverNotes', investigator=R)
        assert a['camera_view'] == last['camera_view'] == '西晒门' and a['wall_clock_minutes'] == 0
        assert (b['qiao_post'], b['qiao_report']) == ('东', '402') and '姐姐回敲' in b['qiao_note'] and '抵缴' in b['shi_report']
        assert c['recorded_mark'] == c['qiao_mark'] == '燕尾' and c['camera_direction'] == '西' and '划走' in c['shi_report']
        assert d.read('MovementLog', investigator=R)[2]['watch_minutes'] == c['wall_clock_minutes'] - 30
        d.act('SetUpWatch', investigator=R, camera='西', qiao_zhen='东', shi_ping='西', reject=True)
        assert walk(d, '西', '穿门')['final_location'] == '天台'
        assert walk(d, '东', '穿门')['door'] == '砖墙'
        assert walk(d, '东', '穿门')['final_location'] == '三楼'
        d.act('TakeStairs', investigator=R, stairwell='西', method='量梯', mark_text='', reject=True)
        d.act('StayPut', investigator=R, stay_mode='睡觉')
        d.act('SetUpWatch', investigator=R, camera='收起', qiao_zhen='西', shi_ping='东')
        assert walk(d, '东', '穿门')['mark'] == '燕尾'
        assert walk(d, '西', '搀扶')['final_location'] == '402'
        d.act('StayPut', investigator=R, stay_mode='睡觉', reject=True)
        d.act('StayPut', investigator=R, stay_mode='等候')
        assert '手铃' in walk(d, '东', '搀扶')['account']
        d.act('CheckOut', investigator=R, decision='核销')
        assert '两人签退' in d.read('BuildingStatus', investigator=R)[0]['outcome']
        d.act('CheckOut', investigator=R, decision='续缴', reject=True)
        d.act('StayPut', investigator=R, stay_mode='等候', reject=True)


@pytest.mark.parametrize('camera', [True, False])
def test_fourthfloor_last_flash_or_sealed_in(camera):
    with ephemeral_server() as server:
        d = Desk(server, 'fourthfloor', 'investigator')
        d.act('Start', author=True, investigator=R, name='蔺岑')
        walk(d, '西', '标门')
        assert walk(d, '西', '量梯')['step_count'] == 9
        d.act('SetUpWatch', investigator=R, camera='西' if camera else '收起', qiao_zhen='自查', shi_ping='东')
        d.act('StayPut', investigator=R, stay_mode='睡觉')
        d.act('CheckOut', investigator=R, decision='公示', reject=True)
        assert walk(d, '西', '穿门')['final_location'] == '402'
        d.act('StayPut', investigator=R, stay_mode='等候')
        attempt = walk(d, '东', '搀扶')
        if camera:
            assert '引闪' in attempt['account'] and d.read('BuildingStatus', investigator=R)[0]['battery_remaining'] == 0
            d.act('CheckOut', investigator=R, decision='核销', reject=True)
            d.act('CheckOut', investigator=R, decision='公示')
            assert '整楼清退' in d.read('BuildingStatus', investigator=R)[0]['outcome']
        else:
            assert attempt['final_location'] == '402'
            for _ in range(10):
                d.act('StayPut', investigator=R, stay_mode='等候')
            end, = d.read('BuildingStatus', investigator=R)
            assert end['hour'] == 6 and '留在402' in end['outcome'] and not end['deposit_deducted']
            d.act('TakeStairs', investigator=R, stairwell='东', method='穿门', mark_text='', reject=True)
