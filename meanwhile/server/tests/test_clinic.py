"""候诊室的昨天：同一列号，两端接人。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_clinic_rotate_then_meet_from_both_ends():
    with ephemeral_server() as server:
        d = Desk(server, 'clinic', 'investigator')
        r = ref('investigator')
        for view in ('候车屏', '末班车', 'rules.investigation.人物', 'rules.investigation.记录'):
            assert d.read(view, 调查员=r) == []
        d.act('对底联', 调查员=r, 单号='slip', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='桑闻竹')
        d.act('接应', 调查员=r, 票号=33, 方式='通报', reject=True)
        roll, = d.act('对底联', 调查员=r, 单号='slip')
        assert roll['目标'] == 55 and roll['成功'] == (roll['点数'] <= 55)
        voucher = int(roll['成功'])
        assert d.read('候车屏', 调查员=r)[0]['转号券'] == voucher
        d.act('对底联', 调查员=r, 单号='again', reject=True)
        d.act('接应', 调查员=r, 票号=32, 方式='耳机', reject=True)
        d.act('收台', 调查员=r, reject=True)
        d.act('转号', 调查员=r)
        q, = d.read('候车屏', 调查员=r)
        assert (q['队首'], q['第二位'], q['队尾'], q['余格'], q['转号券']) == (32, 33, 31, 3 + voucher, 0)
        d.act('接应', 调查员=r, 票号=32, 方式='耳机')
        d.act('接应', 调查员=r, 票号=33, 方式='通报', reject=True)
        d.act('接应', 调查员=r, 票号=31, 方式='通报')
        q, = d.read('候车屏', 调查员=r)
        assert q['队首'] == q['队尾'] == 33 and q['余格'] == voucher
        d.act('接应', 调查员=r, 票号=33, 方式='耳机', reject=True)
        d.act('接应', 调查员=r, 票号=33, 方式='通报', reject=not voucher)
        d.act('收台', 调查员=r)
        end, = d.read('末班车', 调查员=r)
        assert '空行' in end['季棠'] and '夜校群' in end['陶满']
        assert ('作证' if voucher else '落锁') in end['吴望川']
        assert end['作废格数'] == 0


def test_clinic_public_reverse_and_early_departure():
    with ephemeral_server() as server:
        d = Desk(server, 'clinic', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='桑闻竹')
        d.act('对底联', 调查员=r, 单号='slip')
        d.act('接应', 调查员=r, 票号=33, 方式='通报')
        q, = d.read('候车屏', 调查员=r)
        assert (q['队首'], q['队尾'], q['余格']) == (31, 32, 3)
        d.act('收台', 调查员=r)
        d.act('转号', 调查员=r, reject=True)
        d.act('接应', 调查员=r, 票号=32, 方式='通报', reject=True)
        d.act('收台', 调查员=r, reject=True)
        end, = d.read('末班车', 调查员=r)
        assert end['作废格数'] == 3 and '无人认领' in end['季棠'] and '作证' in end['吴望川']
        assert d.read('候车屏', 调查员=r) == [q]
