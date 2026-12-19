"""墙里落雨：验界看落点，领人看两种天色的同一枚印。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_wetwall_boundary_and_selective_return():
    with ephemeral_server() as server:
        d = Desk(server, 'wetwall', 'investigator')
        r = ref('investigator')
        for view in ('SurveyOverview', 'PrintSheets', 'Aftermath'):
            assert not d.read(view, investigator=r)
        d.act('KnockOnWall', investigator=r, tapped_cell=1, reject=True)
        d.act('Start', author=True, investigator=r, name='施照野')
        check, = d.act('InspectDeed', investigator=r, check_id='survey')
        record, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert record['target'] == 55 and record['success'] == check['success'] == (record['roll'] <= 55)
        assert record['lost_sanity'] == 0 and record['roll'] == check['roll']
        sheets = 6 if check['success'] else 5
        d.act('InspectDeed', investigator=r, check_id='retry', reject=True)
        d.act('KnockOnWall', investigator=r, tapped_cell=0, reject=True)
        for i, (strike, sky, hit) in enumerate([(1, '晴', 1), (1, '雨', 2), (2, '晴', 2), (4, '雨', 5)]):
            wall, = d.read('SurveyOverview', investigator=r)
            assert (wall['alley_weather'], wall['sheets_left']) == (sky, sheets - i)
            row, = d.act('KnockOnWall', investigator=r, tapped_cell=strike)
            assert d.read('PrintSheets', investigator=r)[-1] == row
            assert row['imprint_cell'] == hit and ('徐菱' in row['echo']) == (hit == 2)
            if i == 1:
                d.act('SettleDeed', investigator=r, redeem_cell_two=True, redeem_cell_three=False, redeem_cell_four=False, reject=True)
        d.act('SettleDeed', investigator=r, redeem_cell_two=True, redeem_cell_three=False, redeem_cell_four=False)
        end, = d.read('Aftermath', investigator=r)
        assert '停转' in end['west_mill'] and '返青' in end['south_field'] and '传讯' in end['prosecution']
        d.act('KnockOnWall', investigator=r, tapped_cell=3, reject=True)
        d.act('SettleDeed', investigator=r, redeem_cell_two=False, redeem_cell_three=False, redeem_cell_four=False, reject=True)
        assert d.read('SurveyOverview', investigator=r)[0]['sheets_left'] == sheets - 4


def test_wetwall_six_impressions_even_on_failed_search():
    with ephemeral_server() as server:
        d = Desk(server, 'wetwall', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='施照野')
        check, = d.act('InspectDeed', investigator=r, check_id='survey')
        d.act('RepurposeOriginalDeed', investigator=r, reject=True)
        for strike in (2, 1, 3, 2, 4):
            d.act('KnockOnWall', investigator=r, tapped_cell=strike)
        if not check['success']:
            d.act('KnockOnWall', investigator=r, tapped_cell=3, reject=True)
            d.act('RepurposeOriginalDeed', investigator=r)
        d.act('RepurposeOriginalDeed', investigator=r, reject=True)
        d.act('KnockOnWall', investigator=r, tapped_cell=3)
        d.act('KnockOnWall', investigator=r, tapped_cell=1, reject=True)
        assert [p['imprint_cell'] for p in d.read('PrintSheets', investigator=r)] == [2, 2, 3, 3, 4, 4]
        d.act('SettleDeed', investigator=r, redeem_cell_two=True, redeem_cell_three=True, redeem_cell_four=True)
        end, = d.read('Aftermath', investigator=r)
        assert '断水' in end['south_field'] and '取水' in end['east_well']
        assert ('传讯' in end['prosecution']) == check['success']
