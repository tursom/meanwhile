"""紫丁香案卷：套验只读上页，会签只能选两份。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_lilac_two_layers_for_inspection():
    with ephemeral_server() as server:
        d = Desk(server, 'lilac', 'investigator')
        r = ref('investigator')
        for view in ('复查室', '照片', '回执'):
            assert not d.read(view, 调查员=r)
        d.act('验封', 调查员=r, 单号='early', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='浅井千冬')
        d.act('套验', 调查员=r, 上页='绳', 下页='人', reject=True)
        roll, = d.act('验封', 调查员=r, 单号='lilacSeal')
        row, = d.read('rules.investigation.记录', 调查员=r)
        assert row['目标'] == 55 and 1 <= row['点数'] == roll['点数'] <= 100
        assert roll['成功'] == (row['点数'] <= 55) and row['扣理智'] == 0
        d.act('验封', 调查员=r, 单号='again', reject=True)
        d.act('套验', 调查员=r, 上页='绳', 下页='绳', reject=True)
        first, = d.act('套验', 调查员=r, 上页='绳', 下页='人')
        assert first['层次'] == '初记' and '铝箍' in first['字迹']
        d.act('会签', 调查员=r, 页='人', reject=True)
        d.act('套验', 调查员=r, 上页='人', 下页='门')
        for page in ('绳', '人'):
            d.act('会签', 调查员=r, 页=page)
        d.act('递呈', 调查员=r, 去向='移送监察', reject=True)
        last, = d.act('套验', 调查员=r, 上页='绳', 下页='门')
        assert last['层次'] == '批注' and '出库簿' in last['字迹']
        room, = d.read('复查室', 调查员=r)
        assert room['绳页'] == '两层' and room['余签'] == int(roll['成功'])
        d.act('递呈', 调查员=r, 去向='移送监察')
        assert '回避' in d.read('回执', 调查员=r)[0]['后果']
        d.act('递呈', 调查员=r, 去向='留卷待查', reject=True)
        d.act('套验', 调查员=r, 上页='门', 下页='人', reject=True)
        assert d.read('复查室', 调查员=r) == [room]


def test_lilac_repeat_costs_a_seal_and_third_signature_is_refused():
    with ephemeral_server() as server:
        d = Desk(server, 'lilac', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='浅井千冬')
        d.act('验封', 调查员=r, 单号='seal')
        count = d.read('复查室', 调查员=r)[0]['余签']
        assert count in (3, 4)
        for page in ('门', '绳', '人', '门')[:count]:
            d.act('套验', 调查员=r, 上页=page, 下页='人' if page == '门' else '门')
        photos = d.read('照片', 调查员=r)
        assert len(photos) == count and photos[0]['层次'] == '批注'
        if count == 4:
            assert photos[0]['字迹'] == photos[3]['字迹']
        d.act('套验', 调查员=r, 上页='绳', 下页='人', reject=True)
        d.act('会签', 调查员=r, 页='门')
        d.act('会签', 调查员=r, 页='门', reject=True)
        d.act('会签', 调查员=r, 页='绳')
        d.act('会签', 调查员=r, 页='人', reject=True)
        d.act('递呈', 调查员=r, 去向='订正通报')
        assert '撤回' in d.read('回执', 调查员=r)[0]['后果']
