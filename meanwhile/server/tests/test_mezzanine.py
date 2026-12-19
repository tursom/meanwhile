"""两层之间的戏院：换景交换跨距，胸牌反转行进方向。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_mezzanine_rescue_and_receipt():
    with ephemeral_server() as server:
        d = Desk(server, 'mezzanine', 'investigator')
        r = ref('investigator')

        def board():
            return d.read('调度盘', 调查员=r)[0]

        assert not d.read('调度盘', 调查员=r) and not d.read('余响', 调查员=r)
        d.act('换景', 调查员=r, 通路='池座', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='廖循声')
        d.act('散场', 调查员=r, 方式='断索', reject=True)
        check, = d.act('察齿', 调查员=r, 单号='ratchet')
        assert check['目标'] == 55 and check['成功'] == (check['点数'] <= 55)
        assert board()['余拍'] == 9 + check['成功']
        d.act('察齿', 调查员=r, 单号='again', reject=True)
        assert board()['池座通往'] == '吊杆桥'
        d.act('翻胸牌', 调查员=r)
        for stop in ('提词箱', '吊杆桥', '空包厢', '票闸'):
            assert board()['池座通往'] == stop
            d.act('换景', 调查员=r, 通路='池座')
            assert board()['所在'] == stop
            if stop in ('提词箱', '吊杆桥'):
                d.act('签领', 调查员=r)
                d.act('签领', 调查员=r, reject=True)
            if stop == '吊杆桥':
                d.act('翻胸牌', 调查员=r)
            if stop == '空包厢':
                d.act('并座', 调查员=r)
                assert board()['同行'] and not board()['并座销']
                d.act('散场', 调查员=r, 方式='验票', reject=True)
        assert board()['余拍'] == int(check['成功']) and board()['底单']
        d.act('散场', 调查员=r, 方式='烧底单')
        end, = d.read('余响', 调查员=r)
        assert '永闭' in end['物证'] and '带椅' in end['人证']
        d.act('散场', 调查员=r, 方式='验票', reject=True)
        d.act('翻胸牌', 调查员=r, reject=True)


def test_mezzanine_last_beat():
    with ephemeral_server() as server:
        d = Desk(server, 'mezzanine', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='廖循声')
        d.act('换景', 调查员=r, 通路='楼座')
        d.act('并座', 调查员=r, reject=True)
        board, = d.read('调度盘', 调查员=r)
        assert board['所在'] == '空包厢' and board['楼座通往'] == '提词箱'
        d.act('换景', 调查员=r, 通路='池座')
        d.act('散场', 调查员=r, 方式='烧底单', reject=True)
        for _ in range(7):
            d.act('翻胸牌', 调查员=r)
        d.act('换景', 调查员=r, 通路='池座', reject=True)
        d.act('散场', 调查员=r, 方式='断索')
        assert '停业' in d.read('余响', 调查员=r)[0]['出口']
