"""白夜客栈：口供补足窗下线索，或用两次不同的试步洗清嫌疑。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_snowed_coal_and_testimony():
    with ephemeral_server() as server:
        d = Desk(server, 'snowed', 'investigator')
        r = ref('investigator')
        for view in ('夜账', '白砖与雪', '天明'):
            assert not d.read(view, 调查员=r)
        d.act('问话', 调查员=r, 找谁='罗婆', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='池霁川')
        d.act('添炭', 调查员=r, reject=True)
        d.act('问话', 调查员=r, 找谁='罗婆')
        d.act('问话', 调查员=r, 找谁='罗婆', reject=True)
        d.act('试步', 调查员=r, 跺脚数=3)
        d.act('守夜', 调查员=r, 排座='让出我的座', reject=True)
        roll, = d.act('踏雪', 调查员=r, 单号='lowwindow')
        check, = d.read('rules.investigation.记录', 调查员=r)
        assert check['目标'] == 55 and 1 <= check['点数'] == roll['点数'] <= 100
        assert check['成功'] == ('蓝绳' in d.read('夜账', 调查员=r)[0]['窗下']) == (roll['点数'] <= 55)
        d.act('守夜', 调查员=r, 排座='举证同坐', reject=True)
        if not check['成功']:
            d.act('查琴箱', 调查员=r, reject=True)
            d.act('问话', 调查员=r, 找谁='邵准')
            d.act('查琴箱', 调查员=r, reject=True)
        d.act('添炭', 调查员=r)
        d.act('查琴箱', 调查员=r)
        d.act('查琴箱', 调查员=r, reject=True)
        fire, = d.read('夜账', 调查员=r)
        assert fire['炉温'] == (3 if check['成功'] else 2) and fire['炭筐'] == 2
        d.act('守夜', 调查员=r, 排座='举证同坐')
        end, = d.read('天明', 调查员=r)
        assert '撤了' in end['门边'] and '煮粥' in end['早饭'] and '认了' in end['琴声']
        d.act('添炭', 调查员=r, reject=True)
        d.act('守夜', 调查员=r, 排座='让闻杏坐门边', reject=True)
        assert d.read('夜账', 调查员=r) == [fire]


def test_snowed_repeat_with_different_rhythm():
    with ephemeral_server() as server:
        d = Desk(server, 'snowed', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='池霁川')
        d.act('试步', 调查员=r, 跺脚数=1)
        d.act('踏雪', 调查员=r, 单号='one')
        assert not d.read('白砖与雪', 调查员=r)[0]['足以作证']
        d.act('试步', 调查员=r, 跺脚数=4, reject=True)
        d.act('添炭', 调查员=r)
        d.act('试步', 调查员=r, 跺脚数=1, reject=True)
        d.act('试步', 调查员=r, 跺脚数=4)
        d.act('踏雪', 调查员=r, 单号='four')
        tracks, = d.read('白砖与雪', 调查员=r)
        assert (tracks['上回雪印'], tracks['本回雪印'], tracks['厅内待验']) == (1, 4, 0)
        assert tracks['足以作证'] and len(d.read('rules.investigation.记录', 调查员=r)) == 2
        d.act('守夜', 调查员=r, 排座='举证同坐')
        end, = d.read('天明', 调查员=r)
        assert '热水' in end['早饭'] and '饱嗝' in end['琴声']
