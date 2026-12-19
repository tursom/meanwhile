"""玻璃拍卖行：密封投标、出库截箱与午夜回气。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_bidglass_keep_evidence_and_revive():
    with ephemeral_server() as server:
        d = Desk(server, 'bidglass', 'investigator')
        r = ref('investigator')
        for view in ('BiddingDesk', 'GoodsLedger', 'MorningPaper'):
            assert not d.read(view, investigator=r)
        d.act('PlaceBid', investigator=r, bid_amount=0, reject=True)
        d.act('Start', author=True, investigator=r, name='池照棠')
        for base, bid, method, lost in [(2, 3, '照单', 3), (3, 4, '照单', 0), (4, 0, '截箱', 0)]:
            roll, = d.act('FogGlass', investigator=r, check_id=f'mist{base}')
            assert 1 <= roll['roll'] <= 100 and roll['success'] == (roll['roll'] <= 55)
            row, = d.read('BiddingDesk', investigator=r)
            assert row['condensation_marks'] and row['glimpsed_rival_bid'] == (base if roll['success'] else 0)
            d.act('FogGlass', investigator=r, check_id='again', reject=True)
            d.act('PlaceBid', investigator=r, bid_amount=row['silver_dollars'] + 1, reject=True)
            d.act('PlaceBid', investigator=r, bid_amount=bid)
            row, = d.read('BiddingDesk', investigator=r)
            assert row['hammer_price'] == max(base, bid) and row['has_winning_bid'] == (bid > base)
            d.act('PlaceBid', investigator=r, bid_amount=0, reject=True)
            receipt, = d.act('SettleLot', investigator=r, method=method)
            assert receipt['breaths_drained'] == lost
        assert d.read('GoodsLedger', investigator=r) == [dict(glass_cup='带回', air_cylinder='带回', glass_pillow='截毁', breathless_count=3)]
        d.act('CloseCase', investigator=r, release_air=True)
        end, = d.read('MorningPaper', investigator=r)
        assert end['revived_count'] == 3 and end['suffocated_count'] == 0 and '法院' in end['legal_action']
        d.act('CloseCase', investigator=r, release_air=False, reject=True)
        d.act('MakeSecretDeal', investigator=r, buyer='票号', reject=True)


def test_bidglass_tie_fee_and_second_interception():
    with ephemeral_server() as server:
        d = Desk(server, 'bidglass', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='池照棠')
        d.act('PlaceBid', investigator=r, bid_amount=2)
        row, = d.read('BiddingDesk', investigator=r)
        assert not row['has_winning_bid'] and row['silver_dollars'] == 6
        d.act('SettleLot', investigator=r, method='摔碎', reject=True)
        d.act('SettleLot', investigator=r, method='截箱')
        d.act('PlaceBid', investigator=r, bid_amount=0)
        d.act('SettleLot', investigator=r, method='照单')
        d.act('PlaceBid', investigator=r, bid_amount=0)
        d.act('SettleLot', investigator=r, method='截箱', reject=True)
        d.act('MakeSecretDeal', investigator=r, buyer='窑会')
        d.act('MakeSecretDeal', investigator=r, buyer='票号', reject=True)
        d.act('SettleLot', investigator=r, method='截箱')
        d.act('CloseCase', investigator=r, release_air=True, reject=True)
        d.act('CloseCase', investigator=r, release_air=False)
        end, = d.read('MorningPaper', investigator=r)
        assert end['suffocated_count'] == 0 and '拒赔' in end['legal_action']
