"""窑火镇：换班、撤押与七号账。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_kiln_three_ledgers_and_replaced_signature():
    with ephemeral_server() as server:
        d = Desk(server, 'kiln', 'investigator')
        r = ref('investigator')
        assert not d.read('ShiftBoard', investigator=r)
        d.act('WaitForNextShift', investigator=r, reject=True)
        d.act('Start', author=True, investigator=r, name='方雁竹')
        d.act('VisitParty', investigator=r, destination='窑东', reject=True)
        d.act('SeekGuarantor', investigator=r, guarantor='药号', reject=True)
        for place in ['火班', '药号', '窑东']:
            d.act('VisitParty', investigator=r, destination=place)
        d.act('SeekGuarantor', investigator=r, guarantor='窑东', reject=True)
        d.act('SeekGuarantor', investigator=r, guarantor='火班')
        d.act('SeekGuarantor', investigator=r, guarantor='窑东')
        assert d.read('ShiftBoard', investigator=r) == [dict(shift_number=6, duty_label='药号', owner_signed=True, crew_signed=False, pharmacy_signed=False)]
        d.act('SubmitCaseFile', investigator=r, mode='联保', reject=True)
        d.act('SeekGuarantor', investigator=r, guarantor='火班')
        d.act('WaitForNextShift', investigator=r, reject=True)
        d.act('SubmitCaseFile', investigator=r, mode='联保')
        result, = d.read('OfficialReply', investigator=r)
        assert result['resolution'] == '换契' and '八串拨还' in result['medical_levy']
        d.act('SubmitCaseFile', investigator=r, mode='散证', reject=True)


def test_kiln_watch_always_supplies_evidence():
    with ephemeral_server() as server:
        d = Desk(server, 'kiln', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='方雁竹')
        receipt, = d.act('FollowKilnShift', investigator=r, check_id='slip1')
        record, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert record['target'] == 55 and 1 <= record['roll'] == receipt['roll'] <= 100
        assert record['success'] == receipt['success'] == (record['roll'] <= 55)
        assert d.read('ShiftBoard', investigator=r)[0]['shift_number'] == (1 if record['success'] else 2)
        assert '十二串' in d.read('NumberSevenEvidence', investigator=r)[0]['owners_ledger']
        d.act('SubmitCaseFile', investigator=r, mode='散证', reject=True)
        d.act('VisitParty', investigator=r, destination='药号')
        if not record['success']:
            d.act('WaitForNextShift', investigator=r)
        d.act('SeekGuarantor', investigator=r, guarantor='药号')
        d.act('SeekGuarantor', investigator=r, guarantor='窑东')
        d.act('SubmitCaseFile', investigator=r, mode='联保')
        result, = d.read('OfficialReply', investigator=r)
        assert result['resolution'] == '私恤' and '不退' in result['medical_levy']
        d.act('WaitForNextShift', investigator=r, reject=True)
        d.act('VisitParty', investigator=r, destination='火班', reject=True)
