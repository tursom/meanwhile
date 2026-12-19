"""连线小镇：拨号受劫，直插仍能接回真人。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_callbox_diversion_and_recheck():
    with ephemeral_server() as server:
        d = Desk(server, 'callbox', 'investigator')
        r = ref('investigator')

        def board():
            return d.read('OperatorConsole', investigator=r)[0]

        assert not d.read('OperatorConsole', investigator=r) and not d.read('HandoverLog', investigator=r)
        d.act('ConnectCall', investigator=r, originating_number=21, dialed_number=43, reject=True)
        d.act('Start', author=True, investigator=r, name='琼·派克')
        d.act('BridgeLine', investigator=r, added_number=55, reject=True)
        check, = d.act('InspectCallLog', investigator=r, check_id='trace1')
        row, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert row['target'] == 55 and row['success'] == check['success'] == (row['roll'] <= 55)
        assert '21 拨 43' in board()['call_log'] and board()['slots_remaining'] == 7 + check['success']
        d.act('InspectCallLog', investigator=r, check_id='trace2', reject=True)
        d.act('ConnectCall', investigator=r, originating_number=21, dialed_number=34)
        d.act('BridgeLine', investigator=r, added_number=55)
        assert board()['caller_id'] == 55 and board()['borrowed_number'] == 0
        d.act('ConnectCall', investigator=r, originating_number=21, dialed_number=43)
        assert board()['caller_id'] == 21 and board()['added_number'] == 0
        d.act('BridgeLine', investigator=r, added_number=34)
        assert board()['borrowed_number'] == board()['caller_id'] == 55
        d.act('BridgeLine', investigator=r, added_number=55, reject=True)
        d.act('ReviseDirectory', investigator=r, reject=True)
        d.act('ConnectCall', investigator=r, originating_number=21, dialed_number=55)
        assert board()['connected_number'] == 43 and board()['diversion_verified']
        d.act('BridgeLine', investigator=r, added_number=55)
        assert board()['borrowed_number'] == 34 and not board()['diversion_verified']
        d.act('ReviseDirectory', investigator=r, reject=True)
        d.act('ConnectCall', investigator=r, originating_number=21, dialed_number=34)
        assert board()['diversion_verified'] and board()['slots_remaining'] == int(check['success'])
        d.act('ReviseDirectory', investigator=r)
        assert '诊所' in d.read('HandoverLog', investigator=r)[0]['cost']
        d.act('CutCable', investigator=r, reject=True)


def test_callbox_last_slot_and_cut():
    with ephemeral_server() as server:
        d = Desk(server, 'callbox', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='琼')
        d.act('CutCable', investigator=r, reject=True)
        for _ in range(7):
            d.act('ConnectCall', investigator=r, originating_number=55, dialed_number=34)
        d.act('BridgeLine', investigator=r, added_number=34, reject=True)
        d.act('BridgeLine', investigator=r, added_number=43)
        state, = d.read('OperatorConsole', investigator=r)
        assert state['slots_remaining'] == 0 and state['borrowed_number'] == 21
        d.act('ConnectCall', investigator=r, originating_number=55, dialed_number=21, reject=True)
        d.act('ReviseDirectory', investigator=r, reject=True)
        d.act('CutCable', investigator=r)
        assert '干缆' in d.read('HandoverLog', investigator=r)[0]['decision']
        d.act('CutCable', investigator=r, reject=True)
