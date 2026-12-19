"""盐钟岛：借潮过礁与最后一次呼叫。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_saltbell_crossings_and_tug():
    with ephemeral_server() as server:
        d = Desk(server, 'saltbell', 'investigator')
        r = ref('investigator')
        for view in ('TideGauges', 'RescueLog', 'rules.investigation.Profile', 'rules.investigation.CheckHistory'):
            assert d.read(view, investigator=r) == []
        d.act('MarkTime', investigator=r, hammer='铜锤', reject=True)
        d.act('Start', author=True, investigator=r, name='郁小满')
        check, = d.act('InspectBellBase', investigator=r, check_id='bellbase')
        row, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert row['skill'] == '侦查' and row['target'] == 55 and row['lost_sanity'] == 0
        assert 1 <= row['roll'] == check['roll'] <= 100
        assert check['success'] == row['success'] == (row['roll'] <= 55)
        extra = int(check['success'])
        d.act('InspectBellBase', investigator=r, check_id='again', reject=True)
        d.act('MarkTime', investigator=r, hammer='铜锤')
        tide, = d.read('TideGauges', investigator=r)
        assert (tide['time_slot'], tide['east_gauge'], tide['west_gauge'], tide['oil_remaining']) == (2, 1, 5, 3 + extra)
        d.act('CrossReefPath', investigator=r, direction='西礁', reject=True)
        d.act('CrossReefPath', investigator=r, direction='东礁')
        tide, = d.read('TideGauges', investigator=r)
        assert tide['east_gauge'] == tide['west_gauge'] == 2 and tide['survivor_retrieved']
        d.act('MarkTime', investigator=r, hammer='停敲')
        d.act('CrossReefPath', investigator=r, direction='东礁', reject=True)
        d.act('CrossReefPath', investigator=r, direction='西礁')
        d.act('ReportPosition', investigator=r)
        d.act('GuideTugboat', investigator=r, reject=True)
        d.act('MarkTime', investigator=r, hammer='铁锤')
        d.act('GuideTugboat', investigator=r)
        tide, = d.read('TideGauges', investigator=r)
        assert (tide['time_slot'], tide['east_gauge'], tide['oil_remaining']) == (7, 6, extra)
        end, = d.read('RescueLog', investigator=r)
        assert end['rescue_method'] == '引航' and '拖轮餐桌' in end['east_reef_outcome']
        d.act('MarkTime', investigator=r, hammer='停敲', reject=True)
        d.act('GuideTugboat', investigator=r, reject=True)


def test_saltbell_last_tide_without_enough_fuel():
    with ephemeral_server() as server:
        d = Desk(server, 'saltbell', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='郁小满')
        d.act('ReportPosition', investigator=r)
        for hammer in ('铜锤', '停敲', '铁锤', '停敲', '铜锤', '铁锤'):
            d.act('MarkTime', investigator=r, hammer=hammer)
            tide, = d.read('TideGauges', investigator=r)
            delta = {'铜锤': -2, '铁锤': 2, '停敲': 0}[hammer]
            assert tide['east_gauge'] - tide['natural_tide'] == tide['natural_tide'] - tide['west_gauge'] == delta
        d.act('StayOnIsland', investigator=r, reject=True)
        d.act('MarkTime', investigator=r, hammer='铁锤')
        tide, = d.read('TideGauges', investigator=r)
        assert (tide['east_gauge'], tide['oil_remaining']) == (7, 1)
        d.act('MarkTime', investigator=r, hammer='铜锤', reject=True)
        d.act('GuideTugboat', investigator=r, reject=True)
        d.act('StayOnIsland', investigator=r)
        end, = d.read('RescueLog', investigator=r)
        assert '小艇' in end['island_outcome'] and '左脚' in end['east_reef_outcome']
        d.act('StayOnIsland', investigator=r, reject=True)
