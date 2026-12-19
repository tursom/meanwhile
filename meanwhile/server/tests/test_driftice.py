"""冷舱值班表：换班、辨人和收桥。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_driftice_last_bell():
    with ephemeral_server() as server:
        d = Desk(server, 'driftice', 'investigator')
        r = ref('investigator')

        def board():
            return d.read('WatchRoster', investigator=r)[0]

        assert not d.read('WatchRoster', investigator=r) and not d.read('Handover', investigator=r)
        d.act('SwitchGate', investigator=r, active_passage='前舱', reject=True)
        d.act('Start', author=True, investigator=r, name='向知岑')
        d.act('Evacuate', investigator=r, gangway_decision='收桥', reject=True)
        check, = d.act('PeelBackCarbonCopy', investigator=r, check_id='frostlog')
        assert check['target'] == 55 and 1 <= check['roll'] <= 100
        assert ('高穗' in board()['carbon_copy']) == check['success'] == (check['roll'] <= 55)
        d.act('PeelBackCarbonCopy', investigator=r, check_id='again', reject=True)
        assert [board()[k] for k in ('forward_temperature', 'midship_temperature', 'aft_temperature')] == [-30, -18, -6]
        for room, name, temperature in [('后舱', '柳合', 'aft_temperature'), ('前舱', '高穗', 'forward_temperature')]:
            d.act('SwitchGate', investigator=r, active_passage=room)
            assert board()[temperature] == -6
            d.act('IlluminateWindow', investigator=r)
            assert name in board()['last_window_sighting']
            d.act('BringAboard', investigator=r)
            assert board()['active_passage'] == '全闭'
        assert board()['midship_temperature'] == -6
        d.act('SwitchGate', investigator=r, active_passage='前舱')
        assert board()['bells_remaining'] == 0 and board()['midship_temperature'] == -30
        d.act('SwitchGate', investigator=r, active_passage='全闭', reject=True)
        d.act('Evacuate', investigator=r, gangway_decision='收桥')
        result, = d.read('Handover', investigator=r)
        assert result['people_rescued'] == 2 and not result['brought_frost_aboard']
        d.act('Evacuate', investigator=r, gangway_decision='留桥', reject=True)


def test_driftice_cold_lock_and_stowaway():
    with ephemeral_server() as server:
        d = Desk(server, 'driftice', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='向知岑')
        d.act('SwitchGate', investigator=r, active_passage='前舱')
        d.act('BringAboard', investigator=r, reject=True)
        d.act('SwitchGate', investigator=r, active_passage='前舱', reject=True)
        d.act('IlluminateWindow', investigator=r)
        state, = d.read('WatchRoster', investigator=r)
        assert (state['bells_remaining'], state['forward_temperature'], state['midship_temperature'], state['aft_temperature']) == (6, -18, -6, -30)
        d.act('SwitchGate', investigator=r, active_passage='中舱')
        d.act('BringAboard', investigator=r)
        d.act('Evacuate', investigator=r, gangway_decision='留桥')
        result, = d.read('Handover', investigator=r)
        assert result['people_rescued'] == 0 and result['brought_frost_aboard']
        d.act('PeelBackCarbonCopy', investigator=r, check_id='late', reject=True)
        d.act('SwitchGate', investigator=r, active_passage='后舱', reject=True)
        assert not d.read('rules.investigation.CheckHistory', investigator=r)
