"""杯底月食：转动明半与边孔，末次摆法决定印相。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_teacup_proof_and_early_bell():
    with ephemeral_server() as server:
        d = Desk(server, 'teacup', 'investigator')
        r = ref('investigator')
        for view in ('炉边', '红样册', '出片'):
            assert not d.read(view, 调查员=r)
        d.act('抽盘', 调查员=r, 单号='tray', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='桐谷澄')
        check, = d.act('抽盘', 调查员=r, 单号='tray')
        row, = d.read('rules.investigation.记录', 调查员=r)
        assert row['目标'] == 55 and 1 <= row['点数'] == check['点数'] <= 100
        assert row['成功'] == check['成功'] == (row['点数'] <= 55)
        d.act('抽盘', 调查员=r, 单号='again', reject=True)
        if not check['成功']:
            assert '兔北' not in d.read('炉边', 调查员=r)[0]['孔位']
            d.act('拓孔', 调查员=r)
        d.act('拓孔', 调查员=r, reject=True)
        d.act('试晒', 调查员=r)
        desk, = d.read('炉边', 调查员=r)
        assert '兔北' in desk['孔位'] and '漆黑' in desk['试条']
        assert desk['余刻'] == (4 if check['成功'] else 3)
        d.act('鸣铃', 调查员=r, reject=True)
        d.act('叠照', 调查员=r, 甲杯='兔', 甲向='西', 乙杯='兔', 乙向='南', reject=True)
        bad, = d.act('叠照', 调查员=r, 甲杯='兔', 甲向='西', 乙杯='鹭', 乙向='北')
        good, = d.act('叠照', 调查员=r, 甲杯='鲤', 甲向='南', 乙杯='兔', 乙向='西')
        assert (bad['月面'], bad['边星']) == ('西北角明', '西')
        assert (good['月面'], good['边星']) == ('全食', '西')
        assert d.read('红样册', 调查员=r) == [bad, good]
        assert not d.read('出片', 调查员=r)
        d.act('鸣铃', 调查员=r)
        assert '展签改作' in d.read('出片', 调查员=r)[0]['门开后']
        d.act('鸣铃', 调查员=r, reject=True)


@pytest.mark.parametrize('last, ending', [('西', '不能入藏'), ('北', '沿用旧签')])
def test_teacup_zero_uses_last_sample(last, ending):
    with ephemeral_server() as server:
        d = Desk(server, 'teacup', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='桐谷澄')
        d.act('抽盘', 调查员=r, 单号='tray')
        for direction in ('北', '东', '西', '北', last):
            d.act('叠照', 调查员=r, 甲杯='兔', 甲向='北', 乙杯='鲤', 乙向=direction)
        samples = d.read('红样册', 调查员=r)
        assert [s['月面'] for s in samples[:4]] == ['东北角明', '东半明', '全食', '东北角明']
        assert samples[2]['边星'] == '北'
        assert d.read('炉边', 调查员=r)[0]['余刻'] == 0
        assert ending in d.read('出片', 调查员=r)[0]['门开后']
        d.act('试晒', 调查员=r, reject=True)
        d.act('叠照', 调查员=r, 甲杯='兔', 甲向='西', 乙杯='鲤', 乙向='南', reject=True)
        assert d.read('红样册', 调查员=r) == samples
