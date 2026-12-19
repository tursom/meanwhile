"""失物交割单：验链、转签与同人兼领。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_effects_proof_and_transfer():
    with ephemeral_server() as server:
        d = Desk(server, 'effects', 'investigator')
        r = ref('investigator')
        basket = dict(investigator=r, lost_item='提篮', claim_document='青联', signature='胡汛')
        counter = dict(investigator=r, lost_item='计数器', claim_document='黄联转签', signature='陆茂')
        assert not d.read('ClaimsDesk', investigator=r) and not d.read('DuplicateRegister', investigator=r)
        d.act('TestImpression', reject=True, **basket)
        d.act('Start', author=True, investigator=r, name='梁若筠')
        d.act('SettleClaim', reject=True, **basket)
        roll, = d.act('ReassembleStub', investigator=r, check_id='check')
        assert roll['target'] == 55 and roll['success'] == (roll['roll'] <= 55)
        slots = 5 if roll['success'] else 4
        desk, = d.read('ClaimsDesk', investigator=r)
        assert '陆茂' in desk['stub'] and desk['slots_remaining'] == slots
        wrong = dict(counter, claim_document='黄联')
        d.act('SettleClaim', reject=True, **wrong)
        for args in (wrong, counter, basket, counter):
            d.act('TestImpression', **args)
        copies = d.read('DuplicateRegister', investigator=r)
        assert [c['person_in_impression'] for c in copies] == ['', '陆茂', '胡汛', '陆茂']
        assert '05:39' in copies[1]['paper_vision'] == copies[3]['paper_vision']
        assert '05:40' in copies[2]['paper_vision']
        if slots == 5:
            d.act('TestImpression', **basket)
        d.act('TestImpression', reject=True, **basket)
        d.act('RequestOutsideGuard', investigator=r, reject=True)
        d.act('SettleClaim', **basket)
        d.act('SettleClaim', reject=True, **basket)
        assert not d.read('ClaimsDesk', investigator=r)[0]['case_outcome']
        d.act('SettleClaim', **counter)
        end, = d.read('ClaimsDesk', investigator=r)
        assert (end['meal_deliverer'], end['cold_store_entrant']) == ('胡汛', '陆茂') and '一分钟' in end['case_outcome']
        d.act('SettleClaim', reject=True, **counter)


def test_effects_same_person_with_and_without_watch():
    for watch in (False, True):
        with ephemeral_server() as server:
            d = Desk(server, 'effects', 'investigator')
            r = ref('investigator')
            d.act('Start', author=True, investigator=r, name='梁若筠')
            d.act('ReassembleStub', investigator=r, check_id='proof')
            d.act('SettleClaim', investigator=r, lost_item='计数器', claim_document='留柜', signature='无人')
            before, = d.read('ClaimsDesk', investigator=r)
            if watch:
                d.act('RequestOutsideGuard', investigator=r)
                d.act('RequestOutsideGuard', investigator=r, reject=True)
            d.act('SettleClaim', investigator=r, lost_item='提篮', claim_document='青联', signature='胡汛')
            end, = d.read('ClaimsDesk', investigator=r)
            assert end['slots_remaining'] == before['slots_remaining'] - 2 * watch
            assert end['meal_deliverer'] == end['cold_store_entrant'] == '胡汛'
            assert ('封市' if watch else '冻伤') in end['case_outcome']
            d.act('RequestOutsideGuard', investigator=r, reject=True)
            d.act('TestImpression', investigator=r, lost_item='提篮', claim_document='青联', signature='胡汛', reject=True)
