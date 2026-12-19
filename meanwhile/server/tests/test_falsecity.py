"""失焦城：焦面能回退，消失的记忆不能。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_falsecity_walk_home():
    with ephemeral_server() as server:
        d = Desk(server, 'falsecity', 'investigator')
        r = ref('investigator')
        assert not d.read('取景屏', 调查员=r)
        d.act('问司机', 调查员=r, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='卢霁川')
        d.act('问司机', 调查员=r)
        d.act('定影', 调查员=r, reject=True)
        receipt, = d.act('查路牌', 调查员=r, 单号='sign')
        d.act('查路牌', 调查员=r, 单号='again', reject=True)
        check, = d.read('rules.investigation.记录', 调查员=r)
        assert 1 <= check['点数'] == receipt['点数'] <= 100 and check['目标'] == 55
        assert check['成功'] == receipt['成功'] == (check['点数'] <= 55)
        screen, = d.read('取景屏', 调查员=r)
        assert '西仓画三角' in screen['路牌'] and '三个角' in screen['口供']
        assert screen['余电'] == (5 if check['成功'] else 4)
        d.act('移焦', 调查员=r, 新近端=3, reject=True)
        loss, = d.act('移焦', 调查员=r, 新近端=2)
        assert loss['消失'] == '榆巷诊所'
        d.act('寻访', 调查员=r, 站号=4, reject=True)
        d.act('寻访', 调查员=r, 站号=3)
        assert '下一站' in d.read('取景屏', 调查员=r)[0]['东仓']
        d.act('移焦', 调查员=r, 新近端=3)
        d.act('寻访', 调查员=r, 站号=4)
        for near in (2, 1):
            d.act('引路', 调查员=r)
            d.act('引路', 调查员=r, reject=True)
            d.act('移焦', 调查员=r, 新近端=near)
        d.act('引路', 调查员=r)
        assert d.read('取景屏', 调查员=r)[0]['余电'] == screen['余电'] - 4
        d.act('定影', 调查员=r)
        end, = d.read('城市定稿', 调查员=r)
        assert '走出照片' in end['下落'] and '认不出' in end['代价']
        assert end['抹去'] == '东仓夜校、西仓安置楼'
        d.act('移焦', 调查员=r, 新近端=2, reject=True)
        d.act('定影', 调查员=r, reject=True)


def test_falsecity_lost_in_blur():
    with ephemeral_server() as server:
        d = Desk(server, 'falsecity', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='卢霁川')
        d.act('查路牌', 调查员=r, 单号='sign')
        d.act('问司机', 调查员=r)
        for near in (2, 3):
            d.act('移焦', 调查员=r, 新近端=near)
        d.act('寻访', 调查员=r, 站号=4)
        d.act('移焦', 调查员=r, 新近端=2)
        d.act('引路', 调查员=r, reject=True)
        d.act('定影', 调查员=r)
        end, = d.read('城市定稿', 调查员=r)
        assert end['留下'] == '花市、东仓夜校' and '一起消失' in end['下落']
        assert '底噪' in end['代价']
