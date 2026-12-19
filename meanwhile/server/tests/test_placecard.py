"""请留一个空位：杯势随人，落点随席。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_placecard_witnesses_and_choice():
    with ephemeral_server() as server:
        d = Desk(server, 'placecard', 'investigator')
        r = ref('investigator')
        assert not d.read('座次', 调查员=r) and not d.read('账桌', 调查员=r)
        d.act('对饮', 调查员=r, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='陆靛生')
        check, = d.act('摸桌沿', 调查员=r, 单号='groove')
        assert check['成功'] == (check['点数'] <= check['目标']) and check['目标'] == 55
        assert d.read('座次', 调查员=r)[0]['火柴'] == (9 if check['成功'] else 7)
        d.act('摸桌沿', 调查员=r, 单号='again', reject=True)
        d.act('对饮', 调查员=r)
        desk, = d.read('账桌', 调查员=r)
        assert '落盏' in desk['上回听秋棠'] and '举杯' in desk['上回听罗锦'] and not desk['碗底']
        d.act('托话', 调查员=r, 托谁='罗锦', reject=True)
        for seat in (3, 4):
            d.act('换席', 调查员=r, 去几席=seat)
        d.act('对饮', 调查员=r)
        seats, = d.read('座次', 调查员=r)
        assert (seats['秋棠所记'], seats['罗锦所记'], seats['空席']) == ('落', '举', 1)
        d.act('托话', 调查员=r, 托谁='秋棠')
        assert d.read('账桌', 调查员=r)[0]['印契'] == '卖坊'
        d.act('托话', 调查员=r, 托谁='罗锦')
        desk, = d.read('账桌', 调查员=r)
        assert '守灶' in desk['上回听罗锦'] and '卖掉' in desk['碗底']
        d.act('换席', 调查员=r, 去几席=1)
        if check['成功']:
            d.act('托话', 调查员=r, 托谁='罗锦')
            assert d.read('账桌', 调查员=r)[0]['印契'] == '替守'
        d.act('结账', 调查员=r, 如何签='按印')
        assert ('锁上三年' if check['成功'] else '散工') in d.read('账桌', 调查员=r)[0]['散席']
        d.act('结账', 调查员=r, 如何签='烧票', reject=True)
        d.act('对饮', 调查员=r, reject=True)


def test_placecard_empty_bowl_and_last_match():
    with ephemeral_server() as server:
        d = Desk(server, 'placecard', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='陆靛生')
        d.act('结账', 调查员=r, 如何签='烧票', reject=True)
        d.act('换席', 调查员=r, 去几席=1, reject=True)
        d.act('换席', 调查员=r, 去几席=4)
        d.act('对饮', 调查员=r)
        d.act('托话', 调查员=r, 托谁='秋棠')
        assert '举杯' in d.read('账桌', 调查员=r)[0]['碗底']
        d.act('结账', 调查员=r, 如何签='按印', reject=True)
        d.act('换席', 调查员=r, 去几席=1)
        d.act('对饮', 调查员=r)
        d.act('托话', 调查员=r, 托谁='秋棠', reject=True)
        for seat in (2, 3):
            d.act('换席', 调查员=r, 去几席=seat)
        assert d.read('座次', 调查员=r)[0]['火柴'] == 0
        d.act('摸桌沿', 调查员=r, 单号='late', reject=True)
        d.act('换席', 调查员=r, 去几席=1, reject=True)
        d.act('结账', 调查员=r, 如何签='烧票')
        assert '再无凭据' in d.read('账桌', 调查员=r)[0]['散席']
