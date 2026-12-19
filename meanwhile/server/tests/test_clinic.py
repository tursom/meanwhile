"""候诊室的昨天：同一列号，两端接人。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_clinic_rotate_then_meet_from_both_ends():
    with ephemeral_server() as server:
        d = Desk(server, 'clinic', 'investigator')
        r = ref('investigator')
        for view in ('WaitingDisplay', 'LastBus', 'rules.investigation.Profile', 'rules.investigation.CheckHistory'):
            assert d.read(view, investigator=r) == []
        d.act('CheckCarbonCopy', investigator=r, check_id='slip', reject=True)
        d.act('Start', author=True, investigator=r, name='桑闻竹')
        d.act('MeetPassenger', investigator=r, ticket_number=33, channel='通报', reject=True)
        roll, = d.act('CheckCarbonCopy', investigator=r, check_id='slip')
        assert roll['target'] == 55 and roll['success'] == (roll['roll'] <= 55)
        voucher = int(roll['success'])
        assert d.read('WaitingDisplay', investigator=r)[0]['rotation_vouchers'] == voucher
        d.act('CheckCarbonCopy', investigator=r, check_id='again', reject=True)
        d.act('MeetPassenger', investigator=r, ticket_number=32, channel='耳机', reject=True)
        d.act('CloseDesk', investigator=r, reject=True)
        d.act('RotateQueue', investigator=r)
        q, = d.read('WaitingDisplay', investigator=r)
        assert (q['queue_front'], q['second_in_queue'], q['queue_back'], q['slots_remaining'], q['rotation_vouchers']) == (32, 33, 31, 3 + voucher, 0)
        d.act('MeetPassenger', investigator=r, ticket_number=32, channel='耳机')
        d.act('MeetPassenger', investigator=r, ticket_number=33, channel='通报', reject=True)
        d.act('MeetPassenger', investigator=r, ticket_number=31, channel='通报')
        q, = d.read('WaitingDisplay', investigator=r)
        assert q['queue_front'] == q['queue_back'] == 33 and q['slots_remaining'] == voucher
        d.act('MeetPassenger', investigator=r, ticket_number=33, channel='耳机', reject=True)
        d.act('MeetPassenger', investigator=r, ticket_number=33, channel='通报', reject=not voucher)
        d.act('CloseDesk', investigator=r)
        end, = d.read('LastBus', investigator=r)
        assert '空行' in end['ji_tang'] and '夜校群' in end['tao_man']
        assert ('作证' if voucher else '落锁') in end['wu_wangchuan']
        assert end['voided_slots'] == 0


def test_clinic_public_reverse_and_early_departure():
    with ephemeral_server() as server:
        d = Desk(server, 'clinic', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='桑闻竹')
        d.act('CheckCarbonCopy', investigator=r, check_id='slip')
        d.act('MeetPassenger', investigator=r, ticket_number=33, channel='通报')
        q, = d.read('WaitingDisplay', investigator=r)
        assert (q['queue_front'], q['queue_back'], q['slots_remaining']) == (31, 32, 3)
        d.act('CloseDesk', investigator=r)
        d.act('RotateQueue', investigator=r, reject=True)
        d.act('MeetPassenger', investigator=r, ticket_number=32, channel='通报', reject=True)
        d.act('CloseDesk', investigator=r, reject=True)
        end, = d.read('LastBus', investigator=r)
        assert end['voided_slots'] == 3 and '无人认领' in end['ji_tang'] and '作证' in end['wu_wangchuan']
        assert d.read('WaitingDisplay', investigator=r) == [q]
