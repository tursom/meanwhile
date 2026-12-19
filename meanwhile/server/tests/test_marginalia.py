"""借书人不在册：同一册换个借次，读到的就是另一句话。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_marginalia_borrow_order_and_reply():
    with ephemeral_server() as server:
        d = Desk(server, 'marginalia', 'investigator')
        r = ref('investigator')
        for view in ('LibraryCounter', 'AssembledReading', 'Epilogue'):
            assert not d.read(view, investigator=r)
        d.act('InspectBookcase', investigator=r, check_id='cabinet', reject=True)
        d.act('Start', author=True, investigator=r, name='谷映秋')
        assert not d.read('LibraryCounter', investigator=r)[0]['time_signal_first']
        check, = d.act('InspectBookcase', investigator=r, check_id='cabinet')
        d.act('InspectBookcase', investigator=r, check_id='again', reject=True)
        record, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert record['skill'] == '侦查' and record['target'] == 55 and record['lost_sanity'] == 0
        assert 1 <= record['roll'] == check['roll'] <= 100
        assert record['success'] == check['success'] == (record['roll'] <= 55)
        desk, = d.read('LibraryCounter', investigator=r)
        assert bool(desk['loan_dates']) == check['success'] and desk['minutes_remaining'] == 3
        if not check['success']:
            d.act('CrossCheckLoanSlips', investigator=r)
        d.act('CrossCheckLoanSlips', investigator=r, reject=True)
        assert '报时初五' in d.read('LibraryCounter', investigator=r)[0]['loan_dates']
        d.act('Reply', investigator=r, disposition='封存', reject=True)
        d.act('TryBookOrder', investigator=r, first_loan='报时', second_loan='燕巢', last_loan='缝边')
        row, = d.read('AssembledReading', investigator=r)
        assert (row['first_line'], row['second_line'], row['last_line']) == (desk['time_signal_first'], desk['swallow_nest_second'], desk['hem_third'])
        assert row['left_join_matches'] and row['right_join_matches']
        d.act('Reply', investigator=r, disposition='换读')
        assert '慢点' in d.read('Epilogue', investigator=r)[0]['aftermath']
        d.act('Reply', investigator=r, disposition='送播', reject=True)
        d.act('TryBookOrder', investigator=r, first_loan='燕巢', second_loan='缝边', last_loan='报时', reject=True)
        assert d.read('LibraryCounter', investigator=r)[0]['minutes_remaining'] == (2 if check['success'] else 1)


def test_marginalia_deadline_does_not_end_reading():
    with ephemeral_server() as server:
        d = Desk(server, 'marginalia', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='谷映秋')
        d.act('InspectBookcase', investigator=r, check_id='cabinet')
        d.act('TryBookOrder', investigator=r, first_loan='燕巢', second_loan='缝边', last_loan='燕巢', reject=True)
        for minutes in (2, 1, 0):
            d.act('TryBookOrder', investigator=r, first_loan='燕巢', second_loan='缝边', last_loan='报时')
            assert d.read('LibraryCounter', investigator=r)[0]['minutes_remaining'] == minutes
            row, = d.read('AssembledReading', investigator=r)
            assert row['left_join_matches'] and not row['right_join_matches'] and '电台' in row['first_line']
        d.act('Reply', investigator=r, disposition='换读', reject=True)
        d.act('Reply', investigator=r, disposition='送播', reject=True)
        d.act('TryBookOrder', investigator=r, first_loan='报时', second_loan='燕巢', last_loan='缝边')
        desk, = d.read('LibraryCounter', investigator=r)
        assert desk['arrangement_count'] == 4 and desk['minutes_remaining'] == 0
        d.act('Reply', investigator=r, disposition='换读')
        assert '下周三' in d.read('Epilogue', investigator=r)[0]['aftermath']
