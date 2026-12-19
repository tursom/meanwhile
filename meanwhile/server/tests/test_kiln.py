"""窑火镇：换班、撤押与七号账。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_kiln_three_ledgers_and_replaced_signature():
    with ephemeral_server() as server:
        d = Desk(server, 'kiln', 'investigator')
        r = ref('investigator')
        assert not d.read('轮班牌', 调查员=r)
        d.act('候班', 调查员=r, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='方雁竹')
        d.act('走访', 调查员=r, 去处='窑东', reject=True)
        d.act('邀保', 调查员=r, 保人='药号', reject=True)
        for place in ['火班', '药号', '窑东']:
            d.act('走访', 调查员=r, 去处=place)
        d.act('邀保', 调查员=r, 保人='窑东', reject=True)
        d.act('邀保', 调查员=r, 保人='火班')
        d.act('邀保', 调查员=r, 保人='窑东')
        assert d.read('轮班牌', 调查员=r) == [dict(班次=6, 当值方='药号', 东押=True, 工押=False, 药押=False)]
        d.act('交卷', 调查员=r, 方式='联保', reject=True)
        d.act('邀保', 调查员=r, 保人='火班')
        d.act('候班', 调查员=r, reject=True)
        d.act('交卷', 调查员=r, 方式='联保')
        result, = d.read('回批', 调查员=r)
        assert result['办法'] == '换契' and '八串拨还' in result['药捐']
        d.act('交卷', 调查员=r, 方式='散证', reject=True)


def test_kiln_watch_always_supplies_evidence():
    with ephemeral_server() as server:
        d = Desk(server, 'kiln', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='方雁竹')
        receipt, = d.act('跟窑', 调查员=r, 单号='slip1')
        record, = d.read('rules.investigation.记录', 调查员=r)
        assert record['目标'] == 55 and 1 <= record['点数'] == receipt['点数'] <= 100
        assert record['成功'] == receipt['成功'] == (record['点数'] <= 55)
        assert d.read('轮班牌', 调查员=r)[0]['班次'] == (1 if record['成功'] else 2)
        assert '十二串' in d.read('七号凭据', 调查员=r)[0]['东柜']
        d.act('交卷', 调查员=r, 方式='散证', reject=True)
        d.act('走访', 调查员=r, 去处='药号')
        if not record['成功']:
            d.act('候班', 调查员=r)
        d.act('邀保', 调查员=r, 保人='药号')
        d.act('邀保', 调查员=r, 保人='窑东')
        d.act('交卷', 调查员=r, 方式='联保')
        result, = d.read('回批', 调查员=r)
        assert result['办法'] == '私恤' and '不退' in result['药捐']
        d.act('候班', 调查员=r, reject=True)
        d.act('走访', 调查员=r, 去处='火班', reject=True)
