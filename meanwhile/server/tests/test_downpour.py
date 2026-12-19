"""雨停之前：后沟渡队、守店及错过两次救援的夜班。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def power(d, *lines, reject=False):
    d.act('AllocatePower', investigator=R, reject=reject, **{k: k in lines for k in ('hall_lights', 'parking_lot_lights', 'outdoor_speakers', 'drainage_pump')})


def tick(d):
    d.act('AdvanceRound', investigator=R)
    return d.read('NightShift', investigator=R)[0]


def test_downpour_bridge():
    with ephemeral_server() as server:
        d = Desk(server, 'downpour', 'investigator')
        for v in ('NightShift', 'RainTimeline', 'Headcount', 'rules.investigation.CheckHistory', 'rules.investigation.Profile'):
            assert not d.read(v, investigator=R)
        d.act('AdvanceRound', investigator=R, reject=True)
        d.act('Start', author=True, investigator=R, name='唐秋弦')
        d.act('TakeRearDitchRoute', investigator=R, reject=True)
        power(d, 'drainage_pump', 'parking_lot_lights', 'outdoor_speakers', reject=True)
        power(d, 'drainage_pump', 'outdoor_speakers')
        d.act('InspectFootage', investigator=R, check_id='rain04', reject=True)
        check, = d.act('InspectFootage', investigator=R, check_id='frame')
        row, = d.read('rules.investigation.CheckHistory', investigator=R)
        assert 1 <= row['roll'] == check['roll'] <= 100 and row['target'] == 55
        assert row['success'] == check['success'] == (row['roll'] <= 55)
        power(d, reject=True)
        d.act('HandleChore', investigator=R, chore='领路', reject=True)
        assert tick(d)['horn_uses_remaining'] == (2 if row['success'] else 0)
        d.act('InspectFootage', investigator=R, check_id='again', reject=True)
        d.act('HandleChore', investigator=R, chore='拷带' if row['success'] else '翻柜')
        assert tick(d)['water_level'] == 1
        d.act('HandleChore', investigator=R, chore='领路')
        assert tick(d)['threat_proximity'] == 2
        power(d)
        d.act('TakeRearDitchRoute', investigator=R)
        assert tick(d)['ladder_bridge']
        d.act('TakeRearDitchRoute', investigator=R)
        assert tick(d)['water_level'] == 2
        assert d.read('RainTimeline', investigator=R)[-1]['ditch_status'] == '水涨退回'
        power(d, 'parking_lot_lights', 'drainage_pump')
        d.act('HandleChore', investigator=R, chore='鸣车')
        assert tick(d)['threat_proximity'] == 2
        power(d)
        d.act('TakeRearDitchRoute', investigator=R)
        assert tick(d)['threat_proximity'] == 3
        end, = d.read('Headcount', investigator=R)
        assert end['outcome'] == '越沟上山' and end['group_size_including_investigator'] == 9 and end['footage_copy'] == row['success']
        d.act('AdvanceRound', investigator=R, reject=True)
        power(d, 'outdoor_speakers', reject=True)


@pytest.mark.parametrize(('plan', 'ending', 'count'), [
    (['hall_lights', 'drainage_pump outdoor_speakers', 'parking_lot_lights outdoor_speakers', '', 'drainage_pump outdoor_speakers', 'parking_lot_lights', 'hall_lights', 'outdoor_speakers drainage_pump', None, None], '守到雨停', 9),
    (['', '', 'drainage_pump outdoor_speakers', 'parking_lot_lights outdoor_speakers', '', ''], '大厅冲垮', 6),
    ([None, 'drainage_pump'], '被扣回座位', 9),
])
def test_downpour_night_shift(plan, ending, count):
    with ephemeral_server() as server:
        d = Desk(server, 'downpour', 'investigator')
        d.act('Start', author=True, investigator=R, name='唐秋弦')
        for i, setting in enumerate(plan, 1):
            if setting is not None:
                power(d, *setting.split())
            if i == 6 and ending == '守到雨停':
                d.act('HandleChore', investigator=R, chore='鸣车')
            night = tick(d)
            if i == 8:
                assert night['power_remaining'] == 1 and not night['outdoor_speakers'] and not night['drainage_pump']
                power(d, 'parking_lot_lights', 'outdoor_speakers', reject=True)
        history = d.read('RainTimeline', investigator=R)
        end, = d.read('Headcount', investigator=R)
        assert end['outcome'] == ending and end['group_size_including_investigator'] == count
        if ending == '守到雨停':
            assert history[0]['du_ling_drew_curtains'] and [history[i]['inward_pull'] for i in (0, 6)] == [2, 0]
            assert history[-1]['time'] == '23:30' and end['shang_heng'] == '带回备用钥匙'
            assert history[5]['outward_pull'] == 4 and history[5]['threat_proximity'] == 0
        elif ending == '大厅冲垮':
            assert history[2]['alarm_triggered'] and history[-1]['water_level'] == 8
            assert end['side_booth'] == '两人爬上亭顶' and end['shang_heng'] == '消失在车里'
        else:
            assert history[-1]['threat_proximity'] == 6
        d.act('HandleChore', investigator=R, chore='拷带', reject=True)
