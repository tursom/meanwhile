"""连线小镇：拨号受劫，直插仍能接回真人。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_callbox_diversion_and_recheck():
    with ephemeral_server() as server:
        d = Desk(server, 'callbox', 'investigator')
        r = ref('investigator')

        def board():
            return d.read('话务台', 调查员=r)[0]

        assert not d.read('话务台', 调查员=r) and not d.read('交班簿', 调查员=r)
        d.act('接线', 调查员=r, 发端=21, 拨号=43, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='琼·派克')
        d.act('并线', 调查员=r, 加号=55, reject=True)
        check, = d.act('查码', 调查员=r, 单号='trace1')
        row, = d.read('rules.investigation.记录', 调查员=r)
        assert row['目标'] == 55 and row['成功'] == check['成功'] == (row['点数'] <= 55)
        assert '21 拨 43' in board()['码单'] and board()['余格'] == 7 + check['成功']
        d.act('查码', 调查员=r, 单号='trace2', reject=True)
        d.act('接线', 调查员=r, 发端=21, 拨号=34)
        d.act('并线', 调查员=r, 加号=55)
        assert board()['来显'] == 55 and board()['借号'] == 0
        d.act('接线', 调查员=r, 发端=21, 拨号=43)
        assert board()['来显'] == 21 and board()['加号'] == 0
        d.act('并线', 调查员=r, 加号=34)
        assert board()['借号'] == board()['来显'] == 55
        d.act('并线', 调查员=r, 加号=55, reject=True)
        d.act('改簿', 调查员=r, reject=True)
        d.act('接线', 调查员=r, 发端=21, 拨号=55)
        assert board()['实接'] == 43 and board()['复核']
        d.act('并线', 调查员=r, 加号=55)
        assert board()['借号'] == 34 and not board()['复核']
        d.act('改簿', 调查员=r, reject=True)
        d.act('接线', 调查员=r, 发端=21, 拨号=34)
        assert board()['复核'] and board()['余格'] == int(check['成功'])
        d.act('改簿', 调查员=r)
        assert '诊所' in d.read('交班簿', 调查员=r)[0]['代价']
        d.act('切缆', 调查员=r, reject=True)


def test_callbox_last_slot_and_cut():
    with ephemeral_server() as server:
        d = Desk(server, 'callbox', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='琼')
        d.act('切缆', 调查员=r, reject=True)
        for _ in range(7):
            d.act('接线', 调查员=r, 发端=55, 拨号=34)
        d.act('并线', 调查员=r, 加号=34, reject=True)
        d.act('并线', 调查员=r, 加号=43)
        state, = d.read('话务台', 调查员=r)
        assert state['余格'] == 0 and state['借号'] == 21
        d.act('接线', 调查员=r, 发端=55, 拨号=21, reject=True)
        d.act('改簿', 调查员=r, reject=True)
        d.act('切缆', 调查员=r)
        assert '干缆' in d.read('交班簿', 调查员=r)[0]['处置']
        d.act('切缆', 调查员=r, reject=True)
