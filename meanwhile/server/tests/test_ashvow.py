"""守灰人的遗嘱：同样的三声，早一拍和晚一拍。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_ashvow_last_beat_for_the_name():
    with ephemeral_server() as server:
        d = Desk(server, 'ashvow', 'investigator')
        r = ref('investigator')
        for view in ('窑房', '遗嘱回执', 'rules.investigation.人物', 'rules.investigation.记录'):
            assert not d.read(view, 调查员=r)
        d.act('辨遗墨', 调查员=r, 单号='early', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='尹书棠')
        check, = d.act('辨遗墨', 调查员=r, 单号='ink')
        record, = d.read('rules.investigation.记录', 调查员=r)
        assert 1 <= check['点数'] == record['点数'] <= 100
        assert check['成功'] == record['成功'] == (record['点数'] <= 55)
        assert record['目标'] == 55 and record['扣理智'] == 0
        assert d.read('窑房', 调查员=r)[0]['余拍'] == (8 if check['成功'] else 7)
        d.act('验物', 调查员=r, 证物='账页')
        d.act('验物', 调查员=r, 证物='账页', reject=True)
        d.act('唱花', 调查员=r, 花='尺', reject=True)
        d.act('验物', 调查员=r, 证物='钱袋')
        if check['成功']:
            d.act('听拍', 调查员=r)
        d.act('唱花', 调查员=r, 花='尺')  # 两响时唱错，仍可在下一轮唱尺
        room, = d.read('窑房', 调查员=r)
        assert (room['余拍'], room['本拍响数'], room['应声数']) == (4, 3, 0)
        d.act('焚名', 调查员=r, reject=True)
        for flower in '剪尺梭':
            d.act('唱花', 调查员=r, 花=flower)
        room, = d.read('窑房', 调查员=r)
        assert room['余拍'] == 1 and room['应声数'] == 3 and '冯秋纫' in room['账页']
        d.act('焚名', 调查员=r)
        room, = d.read('窑房', 调查员=r)
        assert room['余拍'] == 0 and '□□□' in room['账页']
        assert d.read('遗嘱回执', 调查员=r)[0]['焚去的姓名'] == '冯秋纫'
        d.act('留名', 调查员=r, reject=True)


def test_ashvow_spend_last_beat_on_evidence_and_keep_name():
    with ephemeral_server() as server:
        d = Desk(server, 'ashvow', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='尹书棠')
        check, = d.act('辨遗墨', 调查员=r, 单号='ink')
        for item in ('钱袋', '绣屏'):
            d.act('验物', 调查员=r, 证物=item)
        if check['成功']:
            d.act('听拍', 调查员=r)
        d.act('听拍', 调查员=r)
        for flower in '剪尺梭':
            d.act('唱花', 调查员=r, 花=flower)
        d.act('验物', 调查员=r, 证物='账页')
        assert d.read('窑房', 调查员=r)[0]['余拍'] == 0
        d.act('焚名', 调查员=r, reject=True)
        d.act('留名', 调查员=r)
        end, = d.read('遗嘱回执', 调查员=r)
        assert end['焚去的姓名'] == '' and '合立了碑' in end['余波']
        d.act('留名', 调查员=r, reject=True)
