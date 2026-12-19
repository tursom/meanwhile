"""消去第九行：杯数、柜口偏移与交接。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_chalk_recover_both_tracks_and_consent():
    with ephemeral_server() as server:
        d = Desk(server, 'chalk', 'investigator')
        r = ref('investigator')
        assert not d.read('ChalkboardTable', investigator=r) and not d.read('ExhibitHall', investigator=r)
        d.act('EraseRow', investigator=r, reject=True)
        d.act('Start', author=True, investigator=r, name='祁照青')
        check, = d.act('ReadIndentations', investigator=r, check_id='impression')
        record, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert 1 <= check['roll'] == record['roll'] <= 100 and record['target'] == 55
        assert record['success'] == check['success'] == (record['roll'] <= 55)
        board, = d.read('ChalkboardTable', investigator=r)
        assert board['sheets_remaining'] == (4 if check['success'] else 3) and '四口见三格' in board['indentations']
        d.act('ReadIndentations', investigator=r, check_id='again', reject=True)
        d.act('DistributeCups', investigator=r, lectern_cups=5)
        board, = d.read('ChalkboardTable', investigator=r)
        assert (board['windowsill_cups'], board['cup_change'], board['cabinet_slot_number']) == (1, 2, 4)
        d.act('EraseRow', investigator=r)
        assert d.read('ChalkboardTable', investigator=r)[0]['cabinet_slot_number'] == 2
        d.act('DistributeCups', investigator=r, lectern_cups=0, reject=True)
        d.act('RestoreRow', investigator=r, take_item=True)
        d.act('DistributeCups', investigator=r, lectern_cups=3)
        d.act('HandOff', investigator=r, plan='只展报站声', reject=True)
        d.act('DistributeCups', investigator=r, lectern_cups=0)
        d.act('EraseRow', investigator=r)
        assert d.read('ChalkboardTable', investigator=r)[0]['cabinet_slot_number'] == 7
        d.act('RestoreRow', investigator=r, take_item=True)
        d.act('HandOff', investigator=r, plan='只展报站声', reject=True)
        d.act('DistributeCups', investigator=r, lectern_cups=3)
        d.act('HandOff', investigator=r, plan='只展报站声')
        assert '点名册那一轨封存' in d.read('ExhibitHall', investigator=r)[0]['receipt']
        d.act('EraseRow', investigator=r, reject=True)
        d.act('HandOff', investigator=r, plan='撤下展项', reject=True)


def test_chalk_repeated_offset_and_last_sheet():
    with ephemeral_server() as server:
        d = Desk(server, 'chalk', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='祁照青')
        d.act('HandOff', investigator=r, plan='原状送审', reject=True)
        d.act('DistributeCups', investigator=r, lectern_cups=7, reject=True)
        for n, (cups, slot) in enumerate([(6, 1), (3, 4), (6, 1), (0, 7)], 1):
            d.act('DistributeCups', investigator=r, lectern_cups=cups)
            d.act('EraseRow', investigator=r)
            board, = d.read('ChalkboardTable', investigator=r)
            assert (board['cabinet_slot_number'], board['sheets_remaining'], board['ninth_row']) == (slot, 4 - n, '已擦')
            d.act('EraseRow', investigator=r, reject=True)
            if slot != 7:
                d.act('RestoreRow', investigator=r, take_item=True, reject=True)
            d.act('RestoreRow', investigator=r, take_item=slot == 7)
        d.act('DistributeCups', investigator=r, lectern_cups=3)
        d.act('EraseRow', investigator=r, reject=True)
        d.act('HandOff', investigator=r, plan='只展报站声', reject=True)
        d.act('HandOff', investigator=r, plan='撤下展项')
        assert '撤展回条' in d.read('ExhibitHall', investigator=r)[0]['receipt']
