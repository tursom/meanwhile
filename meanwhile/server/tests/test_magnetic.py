"""墙里的磁带：旧样不随风窗变短，最后一段留给回放。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_magnetic_window_changes_only_live_path():
    with ephemeral_server() as server:
        d = Desk(server, 'magnetic', 'investigator')
        r = ref('investigator')
        assert not d.read('AcousticConsole', investigator=r) and not d.read('HearingEve', investigator=r)
        d.act('RecordSample', investigator=r, reject=True)
        d.act('Start', author=True, investigator=r, name='程砾秋')
        check, = d.act('InspectTapeSplice', investigator=r, check_id='splice')
        assert check['target'] == 55 and check['success'] == (check['roll'] <= 55)
        assert d.read('AcousticConsole', investigator=r)[0]['segments_remaining'] == 7 + int(check['success'])
        d.act('InspectTapeSplice', investigator=r, check_id='again', reject=True)
        d.act('PlayInvertedPhase', investigator=r, reject=True)
        d.act('PassThroughDoor', investigator=r, destination='烫衣间')
        d.act('RecordSample', investigator=r)
        d.act('PassThroughDoor', investigator=r, destination='浴室', reject=True)
        d.act('PassThroughDoor', investigator=r, destination='茶厅')
        d.act('PassThroughDoor', investigator=r, destination='浴室')
        assert d.act('PlayInvertedPhase', investigator=r)[0]['combined_delay'] == 9
        d.act('PassThroughDoor', investigator=r, destination='茶厅')
        d.act('PassThroughDoor', investigator=r, destination='烫衣间')
        desk, = d.read('AcousticConsole', investigator=r)
        assert desk['vent_open'] and (desk['sample_delay'], desk['current_delay']) == (7, 6)
        assert d.act('PlayInvertedPhase', investigator=r)[0]['combined_delay'] == 13
        assert not d.read('AcousticConsole', investigator=r)[0]['confession_recorded']
        d.act('RecordSample', investigator=r)
        assert d.act('PlayInvertedPhase', investigator=r)[0]['combined_delay'] == 12
        d.act('ShutDown', investigator=r, disposition='交带')
        end, = d.read('HearingEve', investigator=r)
        assert '活到了今天' in end['old_case'] and '锁梯口供' in end['tonight']
        d.act('PlayInvertedPhase', investigator=r, reject=True)
        d.act('ShutDown', investigator=r, disposition='消磁', reject=True)


def test_magnetic_last_segment():
    with ephemeral_server() as server:
        d = Desk(server, 'magnetic', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='程砾秋')
        for _ in range(6):
            d.act('RecordSample', investigator=r)
        d.act('RecordSample', investigator=r, reject=True)
        d.act('ShutDown', investigator=r, disposition='消磁', reject=True)
        assert d.act('PlayInvertedPhase', investigator=r)[0]['combined_delay'] == 10
        assert d.read('AcousticConsole', investigator=r)[0]['segments_remaining'] == 0
        d.act('PlayInvertedPhase', investigator=r, reject=True)
        d.act('ShutDown', investigator=r, disposition='消磁')
        end, = d.read('HearingEve', investigator=r)
        assert '仍死于' in end['old_case'] and '泵停了' in end['tonight']
        d.act('InspectTapeSplice', investigator=r, check_id='late', reject=True)
