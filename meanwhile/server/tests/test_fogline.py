"""雾线以北：答的是追迹前方的台，不是吊篮所在的台。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def start(server):
    d = Desk(server, 'fogline', 'investigator')
    assert not d.read('巡山盘', 调查员=R) and not d.read('天明', 调查员=R)
    d.act('校听', 调查员=R, 单号='fogtune', reject=True)
    d.act('开局', author=True, 调查员=R, 姓名='郁听松')
    check, = d.act('校听', 调查员=R, 单号='fogtune')
    row, = d.read('rules.investigation.记录', 调查员=R)
    assert row['目标'] == 55 and 1 <= row['点数'] == check['点数'] <= 100
    assert row['成功'] == check['成功'] == (row['点数'] <= 55)
    assert d.read('巡山盘', 调查员=R)[0]['巡检灯'] == (4 if row['成功'] else 0)
    d.act('校听', 调查员=R, 单号='again', reject=True)
    return d


@pytest.mark.parametrize('route,safe', [('风脊', True), ('雪窖', False)])
def test_fogline_two_voices(route, safe):
    with ephemeral_server() as server:
        d = start(server)
        d.act('撤离', 调查员=R, 去向=route, reject=True)
        d.act('调度', 调查员=R, 作业='收索', 应答=6, reject=True)
        for job, band, basket, track in [('接人', 4, 1, 0), ('收索', 0, 2, 1), ('收索', 0, 3, 2),
                                         ('接人', 5, 3, 2), ('收索', 0, 4, 3), ('收索', 0, 5, 4)]:
            beat, = d.act('调度', 调查员=R, 作业=job, 应答=band)
            assert (beat['篮'], beat['新迹']) == (basket, track)
            if job == '接人':
                d.act('调度', 调查员=R, 作业=job, 应答=band, reject=True)
        panel, = d.read('巡山盘', 调查员=R)
        assert panel['发声'] == 2 and panel['岑冬'] == panel['邬照'] == '登篮'
        assert not d.read('天明', 调查员=R)
        d.act('撤离', 调查员=R, 去向=route)
        end, = d.read('天明', 调查员=R)
        assert end['去向'] == route and (end['窖中人'] == '六人平安') == safe
        d.act('撤离', 调查员=R, 去向='风脊', reject=True)


def test_fogline_wrong_band_catches_basket():
    with ephemeral_server() as server:
        d = start(server)
        d.act('调度', 调查员=R, 作业='收索', 应答=0)
        d.act('调度', 调查员=R, 作业='接人', 应答=1, reject=True)
        d.act('调度', 调查员=R, 作业='收索', 应答=0)
        beat, = d.act('调度', 调查员=R, 作业='接人', 应答=3)
        assert beat['新迹'] == beat['篮'] == 3 and beat['声'] == 1
        end, = d.read('天明', 调查员=R)
        assert end['去向'] == '被追上' and end['窖中人'] == '六人平安'
        d.act('调度', 调查员=R, 作业='收索', 应答=2, reject=True)
