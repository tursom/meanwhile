"""墙里落雨：验界看落点，领人看两种天色的同一枚印。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_wetwall_boundary_and_selective_return():
    with ephemeral_server() as server:
        d = Desk(server, 'wetwall', 'investigator')
        r = ref('investigator')
        for view in ('勘界', '印纸', '余波'):
            assert not d.read(view, 调查员=r)
        d.act('敲墙', 调查员=r, 敲格=1, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='施照野')
        check, = d.act('验契', 调查员=r, 单号='survey')
        record, = d.read('rules.investigation.记录', 调查员=r)
        assert record['目标'] == 55 and record['成功'] == check['成功'] == (record['点数'] <= 55)
        assert record['扣理智'] == 0 and record['点数'] == check['点数']
        sheets = 6 if check['成功'] else 5
        d.act('验契', 调查员=r, 单号='retry', reject=True)
        d.act('敲墙', 调查员=r, 敲格=0, reject=True)
        for i, (strike, sky, hit) in enumerate([(1, '晴', 1), (1, '雨', 2), (2, '晴', 2), (4, '雨', 5)]):
            wall, = d.read('勘界', 调查员=r)
            assert (wall['巷口'], wall['余纸']) == (sky, sheets - i)
            row, = d.act('敲墙', 调查员=r, 敲格=strike)
            assert d.read('印纸', 调查员=r)[-1] == row
            assert row['落格'] == hit and ('徐菱' in row['回音']) == (hit == 2)
            if i == 1:
                d.act('结契', 调查员=r, 赎二=True, 赎三=False, 赎四=False, reject=True)
        d.act('结契', 调查员=r, 赎二=True, 赎三=False, 赎四=False)
        end, = d.read('余波', 调查员=r)
        assert '停转' in end['西磨'] and '返青' in end['南田'] and '传讯' in end['追诉']
        d.act('敲墙', 调查员=r, 敲格=3, reject=True)
        d.act('结契', 调查员=r, 赎二=False, 赎三=False, 赎四=False, reject=True)
        assert d.read('勘界', 调查员=r)[0]['余纸'] == sheets - 4


def test_wetwall_six_impressions_even_on_failed_search():
    with ephemeral_server() as server:
        d = Desk(server, 'wetwall', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='施照野')
        check, = d.act('验契', 调查员=r, 单号='survey')
        d.act('拆用原契', 调查员=r, reject=True)
        for strike in (2, 1, 3, 2, 4):
            d.act('敲墙', 调查员=r, 敲格=strike)
        if not check['成功']:
            d.act('敲墙', 调查员=r, 敲格=3, reject=True)
            d.act('拆用原契', 调查员=r)
        d.act('拆用原契', 调查员=r, reject=True)
        d.act('敲墙', 调查员=r, 敲格=3)
        d.act('敲墙', 调查员=r, 敲格=1, reject=True)
        assert [p['落格'] for p in d.read('印纸', 调查员=r)] == [2, 2, 3, 3, 4, 4]
        d.act('结契', 调查员=r, 赎二=True, 赎三=True, 赎四=True)
        end, = d.read('余波', 调查员=r)
        assert '断水' in end['南田'] and '取水' in end['东井']
        assert ('传讯' in end['追诉']) == check['成功']
