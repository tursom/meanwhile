"""请留一个空位：杯势随人，落点随席。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_placecard_witnesses_and_choice():
    with ephemeral_server() as server:
        d = Desk(server, 'placecard', 'investigator')
        r = ref('investigator')
        assert not d.read('SeatingPlan', investigator=r) and not d.read('SettlementDesk', investigator=r)
        d.act('DrinkTogether', investigator=r, reject=True)
        d.act('Start', author=True, investigator=r, name='陆靛生')
        check, = d.act('SearchTableEdge', investigator=r, check_id='groove')
        assert check['success'] == (check['roll'] <= check['target']) and check['target'] == 55
        assert d.read('SeatingPlan', investigator=r)[0]['matches_left'] == (9 if check['success'] else 7)
        d.act('SearchTableEdge', investigator=r, check_id='again', reject=True)
        d.act('DrinkTogether', investigator=r)
        desk, = d.read('SettlementDesk', investigator=r)
        assert '落盏' in desk['last_heard_from_qiutang'] and '举杯' in desk['last_heard_from_luo_jin'] and not desk['bowl_inscription']
        d.act('RelayMessage', investigator=r, messenger='罗锦', reject=True)
        for seat in (3, 4):
            d.act('ChangeSeats', investigator=r, destination_seat=seat)
        d.act('DrinkTogether', investigator=r)
        seats, = d.read('SeatingPlan', investigator=r)
        assert (seats['qiutang_memory'], seats['luo_jin_memory'], seats['empty_seat']) == ('落', '举', 1)
        d.act('RelayMessage', investigator=r, messenger='秋棠')
        assert d.read('SettlementDesk', investigator=r)[0]['contract_terms'] == '卖坊'
        d.act('RelayMessage', investigator=r, messenger='罗锦')
        desk, = d.read('SettlementDesk', investigator=r)
        assert '守灶' in desk['last_heard_from_luo_jin'] and '卖掉' in desk['bowl_inscription']
        d.act('ChangeSeats', investigator=r, destination_seat=1)
        if check['success']:
            d.act('RelayMessage', investigator=r, messenger='罗锦')
            assert d.read('SettlementDesk', investigator=r)[0]['contract_terms'] == '替守'
        d.act('SettleBill', investigator=r, settlement_method='按印')
        assert ('锁上三年' if check['success'] else '散工') in d.read('SettlementDesk', investigator=r)[0]['banquet_outcome']
        d.act('SettleBill', investigator=r, settlement_method='烧票', reject=True)
        d.act('DrinkTogether', investigator=r, reject=True)


def test_placecard_empty_bowl_and_last_match():
    with ephemeral_server() as server:
        d = Desk(server, 'placecard', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='陆靛生')
        d.act('SettleBill', investigator=r, settlement_method='烧票', reject=True)
        d.act('ChangeSeats', investigator=r, destination_seat=1, reject=True)
        d.act('ChangeSeats', investigator=r, destination_seat=4)
        d.act('DrinkTogether', investigator=r)
        d.act('RelayMessage', investigator=r, messenger='秋棠')
        assert '举杯' in d.read('SettlementDesk', investigator=r)[0]['bowl_inscription']
        d.act('SettleBill', investigator=r, settlement_method='按印', reject=True)
        d.act('ChangeSeats', investigator=r, destination_seat=1)
        d.act('DrinkTogether', investigator=r)
        d.act('RelayMessage', investigator=r, messenger='秋棠', reject=True)
        for seat in (2, 3):
            d.act('ChangeSeats', investigator=r, destination_seat=seat)
        assert d.read('SeatingPlan', investigator=r)[0]['matches_left'] == 0
        d.act('SearchTableEdge', investigator=r, check_id='late', reject=True)
        d.act('ChangeSeats', investigator=r, destination_seat=1, reject=True)
        d.act('SettleBill', investigator=r, settlement_method='烧票')
        assert '再无凭据' in d.read('SettlementDesk', investigator=r)[0]['banquet_outcome']
