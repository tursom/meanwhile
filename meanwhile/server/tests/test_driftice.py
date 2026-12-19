"""冷舱值班表：换班、辨人和收桥。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_driftice_last_bell():
    with ephemeral_server() as server:
        d = Desk(server, 'driftice', 'investigator')
        r = ref('investigator')

        def board():
            return d.read('值班表', 调查员=r)[0]

        assert not d.read('值班表', 调查员=r) and not d.read('交接', 调查员=r)
        d.act('切闸', 调查员=r, 接通='前舱', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='向知岑')
        d.act('撤离', 调查员=r, 处置='收桥', reject=True)
        check, = d.act('揭底联', 调查员=r, 单号='frostlog')
        assert check['目标'] == 55 and 1 <= check['点数'] <= 100
        assert ('高穗' in board()['底联']) == check['成功'] == (check['点数'] <= 55)
        d.act('揭底联', 调查员=r, 单号='again', reject=True)
        assert [board()[k] for k in ('前温', '中温', '后温')] == [-30, -18, -6]
        for room, name in [('后舱', '柳合'), ('前舱', '高穗')]:
            d.act('切闸', 调查员=r, 接通=room)
            assert board()[room[0] + '温'] == -6
            d.act('照窗', 调查员=r)
            assert name in board()['末次照窗']
            d.act('接回', 调查员=r)
            assert board()['接通'] == '全闭'
        assert board()['中温'] == -6
        d.act('切闸', 调查员=r, 接通='前舱')
        assert board()['余铃'] == 0 and board()['中温'] == -30
        d.act('切闸', 调查员=r, 接通='全闭', reject=True)
        d.act('撤离', 调查员=r, 处置='收桥')
        result, = d.read('交接', 调查员=r)
        assert result['实救'] == 2 and not result['带回船霜']
        d.act('撤离', 调查员=r, 处置='留桥', reject=True)


def test_driftice_cold_lock_and_stowaway():
    with ephemeral_server() as server:
        d = Desk(server, 'driftice', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='向知岑')
        d.act('切闸', 调查员=r, 接通='前舱')
        d.act('接回', 调查员=r, reject=True)
        d.act('切闸', 调查员=r, 接通='前舱', reject=True)
        d.act('照窗', 调查员=r)
        state, = d.read('值班表', 调查员=r)
        assert (state['余铃'], state['前温'], state['中温'], state['后温']) == (6, -18, -6, -30)
        d.act('切闸', 调查员=r, 接通='中舱')
        d.act('接回', 调查员=r)
        d.act('撤离', 调查员=r, 处置='留桥')
        result, = d.read('交接', 调查员=r)
        assert result['实救'] == 0 and result['带回船霜']
        d.act('揭底联', 调查员=r, 单号='late', reject=True)
        d.act('切闸', 调查员=r, 接通='后舱', reject=True)
        assert not d.read('rules.investigation.记录', 调查员=r)
