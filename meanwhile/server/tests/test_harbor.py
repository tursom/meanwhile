"""雾港来信：同一张原片，三种收场。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_harbor_checks_and_repeatable_proof():
    with ephemeral_server() as server:
        d = Desk(server, 'harbor', 'reporter')
        r = ref('reporter')
        d.act('晨报', author=True, 调查员=r, 姓名='许砚', 侦查=55)
        assert d.read('rules.investigation.人物', 调查员=r) == [dict(姓名='许砚', 侦查=55, 理智=60, 次数=0)]
        assert not d.read('冲印台', 调查员=r)[0]['信笺']
        d.act('斜照', 调查员=r, 单号='spot', reject=True)
        d.act('查信封', 调查员=r)
        d.act('起样', 调查员=r, 单号='sanity', reject=True)
        spot, = d.act('斜照', 调查员=r, 单号='spot')
        d.act('斜照', 调查员=r, 单号='again', reject=True)
        if not spot['成功']:
            assert '第七张' not in d.read('冲印台', 调查员=r)[0]['刻痕']
            d.act('拓号', 调查员=r)
        desk, = d.read('冲印台', 调查员=r)
        assert '第七张从背面' in desk['刻痕'] and desk['余纸'] == (4 if spot['成功'] else 3)
        sanity, = d.act('起样', 调查员=r, 单号='sanity')
        d.act('起样', 调查员=r, 单号='again', reject=True)
        records = d.read('rules.investigation.记录', 调查员=r)
        assert [(c['序号'], c['项目'], c['目标']) for c in records] == [(1, '侦查', 55), (2, '理智', 60)]
        for row, receipt, loss in zip(records, [spot, sanity], [0, 2], strict=True):
            assert row['单号']['id']['id'] == receipt['单号'] and row['缘由']
            assert 1 <= row['点数'] == receipt['点数'] <= 100
            assert row['成功'] == receipt['成功'] == (row['点数'] <= row['目标'])
            assert row['扣理智'] == (0 if row['成功'] else loss)
        person, = d.read('rules.investigation.人物', 调查员=r)
        assert person['次数'] == 2 and person['理智'] == 60 - records[1]['扣理智']

        d.act('试窗', 调查员=r, 窗号=7, 用水='海水', reject=True)
        for water in ('海水', '清水', '海水'):
            result, = d.act('试窗', 调查员=r, 窗号=1, 用水=water)
            assert d.read('晾纸', 调查员=r)[-1] == result
        strips = d.read('晾纸', 调查员=r)
        assert [p['舱牌'] for p in strips] == [6, 0, 6]
        assert strips[0]['所见'] == strips[2]['所见']
        if spot['成功']:
            d.act('试窗', 调查员=r, 窗号=5, 用水='海水')
            assert d.read('晾纸', 调查员=r)[-1]['舱牌'] == 2
        d.act('试窗', 调查员=r, 窗号=5, 用水='海水', reject=True)
        assert not d.read('收场', 调查员=r)
        d.act('接人', 调查员=r, 窗号=5)
        end, = d.read('收场', 调查员=r)
        assert end['舱牌'] == 2 and '全港' in end['余波']
        d.act('剪片', 调查员=r, reject=True)
        assert d.read('rules.investigation.记录', 调查员=r) == records


@pytest.mark.parametrize('miss', [False, True])
def test_harbor_rubbing_without_or_after_spot(miss):
    with ephemeral_server() as server:
        d = Desk(server, 'harbor', 'reporter')
        r = ref('reporter')
        d.act('晨报', author=True, 调查员=r, 姓名='许砚', 侦查=0)
        d.act('查信封', 调查员=r)
        if miss:
            d.act('斜照', 调查员=r, 单号='spot')
            d.act('起样', 调查员=r, 单号='sanity', reject=True)
        d.act('拓号', 调查员=r)
        d.act('拓号', 调查员=r, reject=True)
        assert len(d.read('rules.investigation.记录', 调查员=r)) == int(miss)
        d.act('起样', 调查员=r, 单号='sanity')
        assert d.read('冲印台', 调查员=r)[0]['余纸'] == 3
        result, = d.act('试窗', 调查员=r, 窗号=5, 用水='海水')
        assert result['舱牌'] == 2 and '邵平' in result['所见']
        if miss:
            d.act('接人', 调查员=r, 窗号=2)
            assert d.read('收场', 调查员=r)[0]['舱牌'] == 5
        else:
            d.act('剪片', 调查员=r)
            assert d.read('收场', 调查员=r)[0]['处置'] == '剪片'
        d.act('接人', 调查员=r, 窗号=5, reject=True)
        d.act('试窗', 调查员=r, 窗号=5, 用水='海水', reject=True)
