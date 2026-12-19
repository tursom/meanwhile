"""失焦城：焦面能回退，消失的记忆不能。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_falsecity_walk_home():
    with ephemeral_server() as server:
        d = Desk(server, 'falsecity', 'investigator')
        r = ref('investigator')
        assert not d.read('Viewfinder', investigator=r)
        d.act('QuestionDriver', investigator=r, reject=True)
        d.act('Start', author=True, investigator=r, name='卢霁川')
        d.act('QuestionDriver', investigator=r)
        d.act('FixImage', investigator=r, reject=True)
        receipt, = d.act('InspectStreetSign', investigator=r, check_id='sign')
        d.act('InspectStreetSign', investigator=r, check_id='again', reject=True)
        check, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert 1 <= check['roll'] == receipt['roll'] <= 100 and check['target'] == 55
        assert check['success'] == receipt['success'] == (check['roll'] <= 55)
        screen, = d.read('Viewfinder', investigator=r)
        assert '西仓画三角' in screen['street_sign'] and '三个角' in screen['driver_statement']
        assert screen['power_remaining'] == (5 if check['success'] else 4)
        d.act('ShiftFocus', investigator=r, new_near_stop=3, reject=True)
        loss, = d.act('ShiftFocus', investigator=r, new_near_stop=2)
        assert loss['vanished_stop'] == '榆巷诊所'
        d.act('SearchStop', investigator=r, stop_number=4, reject=True)
        d.act('SearchStop', investigator=r, stop_number=3)
        assert '下一站' in d.read('Viewfinder', investigator=r)[0]['east_warehouse_clue']
        d.act('ShiftFocus', investigator=r, new_near_stop=3)
        d.act('SearchStop', investigator=r, stop_number=4)
        for near in (2, 1):
            d.act('GuideToNearStop', investigator=r)
            d.act('GuideToNearStop', investigator=r, reject=True)
            d.act('ShiftFocus', investigator=r, new_near_stop=near)
        d.act('GuideToNearStop', investigator=r)
        assert d.read('Viewfinder', investigator=r)[0]['power_remaining'] == screen['power_remaining'] - 4
        d.act('FixImage', investigator=r)
        end, = d.read('FinalCity', investigator=r)
        assert '走出照片' in end['whereabouts'] and '认不出' in end['cost']
        assert end['erased_places'] == '东仓夜校、西仓安置楼'
        d.act('ShiftFocus', investigator=r, new_near_stop=2, reject=True)
        d.act('FixImage', investigator=r, reject=True)


def test_falsecity_lost_in_blur():
    with ephemeral_server() as server:
        d = Desk(server, 'falsecity', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='卢霁川')
        d.act('InspectStreetSign', investigator=r, check_id='sign')
        d.act('QuestionDriver', investigator=r)
        for near in (2, 3):
            d.act('ShiftFocus', investigator=r, new_near_stop=near)
        d.act('SearchStop', investigator=r, stop_number=4)
        d.act('ShiftFocus', investigator=r, new_near_stop=2)
        d.act('GuideToNearStop', investigator=r, reject=True)
        d.act('FixImage', investigator=r)
        end, = d.read('FinalCity', investigator=r)
        assert end['preserved_places'] == '花市、东仓夜校' and '一起消失' in end['whereabouts']
        assert '底噪' in end['cost']
