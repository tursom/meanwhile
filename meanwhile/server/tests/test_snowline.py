"""雪线以上：进山、错峰和无人替你走的回程。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def step(d, move, foil=False):
    d.act('定步', 调查员=R, 脚步=move, 展箔=foil)
    d.act('过风', 调查员=R)


def test_snowline_split_rescue_and_core():
    with ephemeral_server() as server:
        d = Desk(server, 'snowline', 'investigator')
        for view in ('风口', '双路', '点名'):
            assert not d.read(view, 调查员=R)
        d.act('过风', 调查员=R, reject=True)
        d.act('开局', author=True, 调查员=R, 姓名='陆葵宁')
        d.act('过风', 调查员=R, reject=True)
        check, = d.act('辨霜', 调查员=R, 单号='sheet1')
        record, = d.read('rules.investigation.记录', 调查员=R)
        assert record['目标'] == 55 and record['点数'] == check['点数']
        assert record['成功'] == (check['点数'] <= 55)
        d.act('辨霜', 调查员=R, 单号='sheet2', reject=True)
        for layer in (2, 3):
            step(d, '上行', True)
            wind, = d.read('风口', 调查员=R)
            assert (wind['上阵风层'], wind['来风层'], wind['上阵遮护']) == (layer, layer + 1, '两人共遮')
        assert wind['余箔'] == int(record['成功']) and wind['戚澜下一落点'] == 2
        d.act('匀氧', 调查员=R, 托付='取芯')
        d.act('匀氧', 调查员=R, 托付='救人', reject=True)
        assert d.read('风口', 调查员=R)[0]['戚澜下一落点'] == 4
        d.act('接橇', 调查员=R)
        d.act('定步', 调查员=R, 脚步='上行', 展箔=False, reject=True)
        step(d, '下撤')
        s, = d.read('双路', 调查员=R)
        assert (s['我层'], s['我温'], s['我氧'], s['戚层'], s['戚温'], s['戚氧']) == (2, 5, 4, 4, 6, 5)
        assert s['晶芯'] == '戚澜' and d.read('风口', 调查员=R)[0]['来风层'] == 5
        step(d, '下撤')
        step(d, '下撤')
        assert not d.read('点名', 调查员=R)
        for _ in range(2):
            d.act('过风', 调查员=R)
        assert d.read('点名', 调查员=R) == [dict(调查员回营=True, 戚澜回营=True, 唐苇='活着回营', 晶芯='送达营地')]
        d.act('过风', 调查员=R, reject=True)


@pytest.mark.parametrize('entrust', [False, True])
def test_snowline_commitment_changes_solo_return(entrust):
    with ephemeral_server() as server:
        d = Desk(server, 'snowline', 'investigator')
        d.act('开局', author=True, 调查员=R, 姓名='陆葵宁')
        if entrust:
            d.act('匀氧', 调查员=R, 托付='救人')
        step(d, '上行', True)
        step(d, '上行', True)
        d.act('定步', 调查员=R, 脚步='上行', 展箔=True, reject=True)
        step(d, '上行')
        for _ in range(3):
            step(d, '下撤')
        s, = d.read('双路', 调查员=R)
        assert (s['我层'], s['我温'], s['我氧']) == (1, 0, 0 if entrust else 2)
        end, = d.read('点名', 调查员=R)
        assert not end['调查员回营'] and end['戚澜回营'] and end['晶芯'] == '遗在途中'
        assert end['唐苇'] == ('活着回营' if entrust else '封在三层')
        d.act('定步', 调查员=R, 脚步='下撤', 展箔=False, reject=True)
