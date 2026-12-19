"""失物交割单：验链、转签与同人兼领。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_effects_proof_and_transfer():
    with ephemeral_server() as server:
        d = Desk(server, 'effects', 'investigator')
        r = ref('investigator')
        basket = dict(调查员=r, 失物='提篮', 凭据='青联', 签名='胡汛')
        counter = dict(调查员=r, 失物='计数器', 凭据='黄联转签', 签名='陆茂')
        assert not d.read('交割台', 调查员=r) and not d.read('副联册', 调查员=r)
        d.act('试压', reject=True, **basket)
        d.act('开局', author=True, 调查员=r, 姓名='梁若筠')
        d.act('交割', reject=True, **basket)
        roll, = d.act('拼存根', 调查员=r, 单号='check')
        assert roll['目标'] == 55 and roll['成功'] == (roll['点数'] <= 55)
        slots = 5 if roll['成功'] else 4
        desk, = d.read('交割台', 调查员=r)
        assert '陆茂' in desk['存根'] and desk['余格'] == slots
        wrong = dict(counter, 凭据='黄联')
        d.act('交割', reject=True, **wrong)
        for args in (wrong, counter, basket, counter):
            d.act('试压', **args)
        copies = d.read('副联册', 调查员=r)
        assert [c['影中人'] for c in copies] == ['', '陆茂', '胡汛', '陆茂']
        assert '05:39' in copies[1]['纸影'] == copies[3]['纸影']
        assert '05:40' in copies[2]['纸影']
        if slots == 5:
            d.act('试压', **basket)
        d.act('试压', reject=True, **basket)
        d.act('请外哨', 调查员=r, reject=True)
        d.act('交割', **basket)
        d.act('交割', reject=True, **basket)
        assert not d.read('交割台', 调查员=r)[0]['结案']
        d.act('交割', **counter)
        end, = d.read('交割台', 调查员=r)
        assert (end['送饭人'], end['入库人']) == ('胡汛', '陆茂') and '一分钟' in end['结案']
        d.act('交割', reject=True, **counter)


def test_effects_same_person_with_and_without_watch():
    for watch in (False, True):
        with ephemeral_server() as server:
            d = Desk(server, 'effects', 'investigator')
            r = ref('investigator')
            d.act('开局', author=True, 调查员=r, 姓名='梁若筠')
            d.act('拼存根', 调查员=r, 单号='proof')
            d.act('交割', 调查员=r, 失物='计数器', 凭据='留柜', 签名='无人')
            before, = d.read('交割台', 调查员=r)
            if watch:
                d.act('请外哨', 调查员=r)
                d.act('请外哨', 调查员=r, reject=True)
            d.act('交割', 调查员=r, 失物='提篮', 凭据='青联', 签名='胡汛')
            end, = d.read('交割台', 调查员=r)
            assert end['余格'] == before['余格'] - 2 * watch
            assert end['送饭人'] == end['入库人'] == '胡汛'
            assert ('封市' if watch else '冻伤') in end['结案']
            d.act('请外哨', 调查员=r, reject=True)
            d.act('试压', 调查员=r, 失物='提篮', 凭据='青联', 签名='胡汛', reject=True)
