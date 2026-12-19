"""借书人不在册：同一册换个借次，读到的就是另一句话。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_marginalia_borrow_order_and_reply():
    with ephemeral_server() as server:
        d = Desk(server, 'marginalia', 'investigator')
        r = ref('investigator')
        for view in ('柜台', '拼读', '散场'):
            assert not d.read(view, 调查员=r)
        d.act('查柜', 调查员=r, 单号='cabinet', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='谷映秋')
        assert not d.read('柜台', 调查员=r)[0]['报时一']
        check, = d.act('查柜', 调查员=r, 单号='cabinet')
        d.act('查柜', 调查员=r, 单号='again', reject=True)
        record, = d.read('rules.investigation.记录', 调查员=r)
        assert record['项目'] == '侦查' and record['目标'] == 55 and record['扣理智'] == 0
        assert 1 <= record['点数'] == check['点数'] <= 100
        assert record['成功'] == check['成功'] == (record['点数'] <= 55)
        desk, = d.read('柜台', 调查员=r)
        assert bool(desk['借期']) == check['成功'] and desk['余分'] == 3
        if not check['成功']:
            d.act('对票', 调查员=r)
        d.act('对票', 调查员=r, reject=True)
        assert '报时初五' in d.read('柜台', 调查员=r)[0]['借期']
        d.act('回话', 调查员=r, 处置='封存', reject=True)
        d.act('试排', 调查员=r, 首借='报时', 次借='燕巢', 末借='缝边')
        row, = d.read('拼读', 调查员=r)
        assert (row['首句'], row['次句'], row['末句']) == (desk['报时一'], desk['燕巢二'], desk['缝边三'])
        assert row['左缝'] and row['右缝']
        d.act('回话', 调查员=r, 处置='换读')
        assert '慢点' in d.read('散场', 调查员=r)[0]['余波']
        d.act('回话', 调查员=r, 处置='送播', reject=True)
        d.act('试排', 调查员=r, 首借='燕巢', 次借='缝边', 末借='报时', reject=True)
        assert d.read('柜台', 调查员=r)[0]['余分'] == (2 if check['成功'] else 1)


def test_marginalia_deadline_does_not_end_reading():
    with ephemeral_server() as server:
        d = Desk(server, 'marginalia', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='谷映秋')
        d.act('查柜', 调查员=r, 单号='cabinet')
        d.act('试排', 调查员=r, 首借='燕巢', 次借='缝边', 末借='燕巢', reject=True)
        for minutes in (2, 1, 0):
            d.act('试排', 调查员=r, 首借='燕巢', 次借='缝边', 末借='报时')
            assert d.read('柜台', 调查员=r)[0]['余分'] == minutes
            row, = d.read('拼读', 调查员=r)
            assert row['左缝'] and not row['右缝'] and '电台' in row['首句']
        d.act('回话', 调查员=r, 处置='换读', reject=True)
        d.act('回话', 调查员=r, 处置='送播', reject=True)
        d.act('试排', 调查员=r, 首借='报时', 次借='燕巢', 末借='缝边')
        desk, = d.read('柜台', 调查员=r)
        assert desk['排次'] == 4 and desk['余分'] == 0
        d.act('回话', 调查员=r, 处置='换读')
        assert '下周三' in d.read('散场', 调查员=r)[0]['余波']
