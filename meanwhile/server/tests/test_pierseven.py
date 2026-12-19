"""第七码头：实发、雾窗显字和船主决策是三个不同的时点。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_pierseven_relay_and_split_delivery():
    with ephemeral_server() as server:
        d = Desk(server, 'pierseven', 'investigator')
        p = dict(investigator=ref('investigator'))
        for view in ('LampRoom', 'NavigationChart', 'SignalTimeline'):
            assert not d.read(view, **p)
        d.act('AdvanceOneMinute', reject=True, **p)
        d.act('Start', author=True, name='陶沅秋', **p)
        result, = d.act('InspectBackingSheet', check_id='paper', **p)
        row, = d.read('rules.investigation.CheckHistory', **p)
        assert 1 <= row['roll'] == result['roll'] <= 100 and row['target'] == 55
        assert row['success'] == ('负三分' in d.read('LampRoom', **p)[0]['backing_sheet']) == (row['roll'] <= 55)
        d.act('InspectBackingSheet', check_id='again', reject=True, **p)
        for _ in range(2):
            d.act('SendLightSignal', direction='东', signal='长短', **p)
            d.act('LockGangway', direction='东', reject=True, **p)
            assert d.read('NavigationChart', **p)[0]['east_distance'] == 4
            d.act('AdvanceOneMinute', **p)
        d.act('LockGangway', direction='西', **p)
        d.act('AdvanceOneMinute', **p)
        d.act('LockGangway', direction='东', reject=True, **p)
        d.act('HoistCargoNet', **p)
        d.act('AdvanceOneMinute', **p)
        d.act('SendLightSignal', direction='西', signal='长短', **p)
        d.act('AdvanceOneMinute', **p)
        d.act('SendLightSignal', direction='西', signal='短长', reject=True, **p)
        assert d.read('LampRoom', **p)[0]['battery_charges'] == 0
        for _ in range(2):
            d.act('AdvanceOneMinute', **p)
        log = d.read('SignalTimeline', **p)
        assert [(r['west_display'], r['west_distance']) for r in log] == [
            ('', 4), ('长短', 3), ('短长', 3), ('短长', 3), ('长短', 2), ('', 1), ('', 0)]
        assert [r['east_distance'] for r in log] == [4, 3, 2, 1, 0, 0, 0]
        assert log[-1]['east_display'] == '短长'
        end, = d.read('NavigationChart', **p)
        assert end['shift_over'] and '进隔离廊' in end['west_vessel_outcome'] and '一箱' in end['east_vessel_outcome']
        d.act('AdvanceOneMinute', reject=True, **p)


def test_pierseven_overlap_probe_and_last_minute():
    with ephemeral_server() as server:
        d = Desk(server, 'pierseven', 'investigator')
        p = dict(investigator=ref('investigator'))
        d.act('Start', author=True, name='陶沅秋', **p)
        d.act('SendLightSignal', direction='西', signal='短短长', **p)
        d.act('AdvanceOneMinute', **p)
        d.act('SendLightSignal', direction='西', signal='短长', **p)
        d.act('AdvanceOneMinute', **p)
        d.act('TakeImpression', **p)
        assert '负一分' in d.read('LampRoom', **p)[0]['backing_sheet']
        d.act('AdvanceOneMinute', **p)
        d.act('LockGangway', direction='东', **p)
        d.act('AdvanceOneMinute', **p)
        log = d.read('SignalTimeline', **p)
        assert log[0]['west_display'] == '短短长' and log[2]['east_display'] == '长短短'
        assert log[1]['west_display'] == '重光' and log[1]['west_advancing']
        assert log[3]['east_clearance_count'] == 1 and log[3]['east_distance'] == 4
        d.act('SendLightSignal', direction='东', signal='长短', **p)
        for _ in range(4):
            d.act('AdvanceOneMinute', **p)
        end, = d.read('NavigationChart', **p)
        assert end['shift_over'] and '越栏' in end['west_vessel_outcome'] and '两箱' in end['east_vessel_outcome']
        assert d.read('LampRoom', **p)[0]['battery_charges'] == 2
        d.act('SendLightSignal', direction='东', signal='短长', reject=True, **p)
        d.act('AdvanceOneMinute', reject=True, **p)
