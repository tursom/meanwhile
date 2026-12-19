"""两层之间的戏院：换景交换跨距，胸牌反转行进方向。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_mezzanine_rescue_and_receipt():
    with ephemeral_server() as server:
        d = Desk(server, 'mezzanine', 'investigator')
        r = ref('investigator')

        def board():
            return d.read('StageControlPanel', investigator=r)[0]

        assert not d.read('StageControlPanel', investigator=r) and not d.read('Aftermath', investigator=r)
        d.act('ChangeScene', investigator=r, route='池座', reject=True)
        d.act('Start', author=True, investigator=r, name='廖循声')
        d.act('LeaveTheater', investigator=r, method='断索', reject=True)
        check, = d.act('InspectRatchet', investigator=r, check_id='ratchet')
        assert check['target'] == 55 and check['success'] == (check['roll'] <= 55)
        assert board()['beats_remaining'] == 9 + check['success']
        d.act('InspectRatchet', investigator=r, check_id='again', reject=True)
        assert board()['stalls_destination'] == '吊杆桥'
        d.act('FlipBadge', investigator=r)
        for stop in ('提词箱', '吊杆桥', '空包厢', '票闸'):
            assert board()['stalls_destination'] == stop
            d.act('ChangeScene', investigator=r, route='池座')
            assert board()['location'] == stop
            if stop in ('提词箱', '吊杆桥'):
                d.act('SignForItem', investigator=r)
                d.act('SignForItem', investigator=r, reject=True)
            if stop == '吊杆桥':
                d.act('FlipBadge', investigator=r)
            if stop == '空包厢':
                d.act('JoinSeats', investigator=r)
                assert board()['has_companion'] and not board()['has_seat_pin']
                d.act('LeaveTheater', investigator=r, method='验票', reject=True)
        assert board()['beats_remaining'] == int(check['success']) and board()['has_order_copy']
        d.act('LeaveTheater', investigator=r, method='烧底单')
        end, = d.read('Aftermath', investigator=r)
        assert '永闭' in end['physical_evidence'] and '带椅' in end['witness']
        d.act('LeaveTheater', investigator=r, method='验票', reject=True)
        d.act('FlipBadge', investigator=r, reject=True)


def test_mezzanine_last_beat():
    with ephemeral_server() as server:
        d = Desk(server, 'mezzanine', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='廖循声')
        d.act('ChangeScene', investigator=r, route='楼座')
        d.act('JoinSeats', investigator=r, reject=True)
        board, = d.read('StageControlPanel', investigator=r)
        assert board['location'] == '空包厢' and board['balcony_destination'] == '提词箱'
        d.act('ChangeScene', investigator=r, route='池座')
        d.act('LeaveTheater', investigator=r, method='烧底单', reject=True)
        for _ in range(7):
            d.act('FlipBadge', investigator=r)
        d.act('ChangeScene', investigator=r, route='池座', reject=True)
        d.act('LeaveTheater', investigator=r, method='断索')
        assert '停业' in d.read('Aftermath', investigator=r)[0]['exit_outcome']
