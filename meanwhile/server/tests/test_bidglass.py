"""玻璃拍卖行：密封投标、出库截箱与午夜回气。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_bidglass_keep_evidence_and_revive():
    with ephemeral_server() as server:
        d = Desk(server, 'bidglass', 'investigator')
        r = ref('investigator')
        for view in ('叫价台', '货簿', '早报'):
            assert not d.read(view, 调查员=r)
        d.act('投标', 调查员=r, 报价=0, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='池照棠')
        for base, bid, method, lost in [(2, 3, '照单', 3), (3, 4, '照单', 0), (4, 0, '截箱', 0)]:
            roll, = d.act('呵气', 调查员=r, 单号=f'mist{base}')
            assert 1 <= roll['点数'] <= 100 and roll['成功'] == (roll['点数'] <= 55)
            row, = d.read('叫价台', 调查员=r)
            assert row['雾迹'] and row['偷见底标'] == (base if roll['成功'] else 0)
            d.act('呵气', 调查员=r, 单号='again', reject=True)
            d.act('投标', 调查员=r, 报价=row['银元'] + 1, reject=True)
            d.act('投标', 调查员=r, 报价=bid)
            row, = d.read('叫价台', 调查员=r)
            assert row['槌价'] == max(base, bid) and row['中标'] == (bid > base)
            d.act('投标', 调查员=r, 报价=0, reject=True)
            receipt, = d.act('交割', 调查员=r, 办法=method)
            assert receipt['被抽'] == lost
        assert d.read('货簿', 调查员=r) == [dict(料杯='带回', 风筒='带回', 料枕='截毁', 失息=3)]
        d.act('结案', 调查员=r, 放气=True)
        end, = d.read('早报', 调查员=r)
        assert end['复苏'] == 3 and end['窒息'] == 0 and '法院' in end['追诉']
        d.act('结案', 调查员=r, 放气=False, reject=True)
        d.act('密约', 调查员=r, 买家='票号', reject=True)


def test_bidglass_tie_fee_and_second_interception():
    with ephemeral_server() as server:
        d = Desk(server, 'bidglass', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='池照棠')
        d.act('投标', 调查员=r, 报价=2)
        row, = d.read('叫价台', 调查员=r)
        assert not row['中标'] and row['银元'] == 6
        d.act('交割', 调查员=r, 办法='摔碎', reject=True)
        d.act('交割', 调查员=r, 办法='截箱')
        d.act('投标', 调查员=r, 报价=0)
        d.act('交割', 调查员=r, 办法='照单')
        d.act('投标', 调查员=r, 报价=0)
        d.act('交割', 调查员=r, 办法='截箱', reject=True)
        d.act('密约', 调查员=r, 买家='窑会')
        d.act('密约', 调查员=r, 买家='票号', reject=True)
        d.act('交割', 调查员=r, 办法='截箱')
        d.act('结案', 调查员=r, 放气=True, reject=True)
        d.act('结案', 调查员=r, 放气=False)
        end, = d.read('早报', 调查员=r)
        assert end['窒息'] == 0 and '拒赔' in end['追诉']
