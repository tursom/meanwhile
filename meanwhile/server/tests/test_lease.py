"""合租条款：复写纸只留末稿，提案不等于承诺。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_lease_shared_radio():
    with ephemeral_server() as server:
        d = Desk(server, 'lease', 'investigator')
        r = ref('investigator')
        for view in ('Tabletop', 'TestPrintLog', 'NextMorning', 'rules.investigation.Profile', 'rules.investigation.CheckHistory'):
            assert d.read(view, investigator=r) == []
        d.act('DiscussShifts', investigator=r, reject=True)
        d.act('Start', author=True, investigator=r, name='栗原千秋')
        d.act('MakeTestPrint', investigator=r, my_shift='留空', housemate_shift='听夜赛', reject=True)
        d.act('DiscussShifts', investigator=r)
        d.act('RenewLease', investigator=r, confirmed_draft_number=0, reject=True)
        check, = d.act('InspectWritingPad', investigator=r, check_id='board')
        d.act('InspectWritingPad', investigator=r, check_id='again', reject=True)
        record, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert record['target'] == 55 and record['lost_sanity'] == 0
        assert 1 <= record['roll'] == check['roll'] <= 100
        assert record['success'] == check['success'] == (record['roll'] <= 55)
        desk, = d.read('Tabletop', investigator=r)
        assert desk['carbon_sheets'] == 3 + int(record['success']) and desk['indentations']

        for shift in ('留空', '听夜赛', '捏饭团'):
            slip, = d.act('MakeTestPrint', investigator=r, my_shift=shift, housemate_shift='听夜赛')
            assert d.read('TestPrintLog', investigator=r)[-1] == slip
        assert [(s['rice_cooker'], s['thermos'], s['radio']) for s in d.read('TestPrintLog', investigator=r)] == [
            ('二〇三室', '律', '律'), ('二〇三室', '两人', '两人'), ('调查员', '律', '两人')]
        d.act('RenewLease', investigator=r, confirmed_draft_number=2, reject=True)
        d.act('RenewLease', investigator=r, confirmed_draft_number=3)
        end, = d.read('NextMorning', investigator=r)
        assert end['effective_draft'] == 3 and '调频轮' in end['morning_outcome']
        d.act('DeclineRenewal', investigator=r, reject=True)
        d.act('MakeTestPrint', investigator=r, my_shift='装便当', housemate_shift='装便当', reject=True)


def test_lease_can_walk_away_after_last_copy():
    with ephemeral_server() as server:
        d = Desk(server, 'lease', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='栗原千秋')
        d.act('DiscussShifts', investigator=r)
        for shift in ('装便当', '听夜赛', '装便当'):
            d.act('MakeTestPrint', investigator=r, my_shift=shift, housemate_shift='装便当')
        d.act('MakeTestPrint', investigator=r, my_shift='留空', housemate_shift='装便当', reject=True)
        first, other, last = d.read('TestPrintLog', investigator=r)
        assert first | {'draft_number': 3} == last and last['radio'] == '二〇三室'
        assert other['radio'] == '调查员' and other['thermos'] == '两人'
        d.act('DeclineRenewal', investigator=r)
        d.act('RenewLease', investigator=r, confirmed_draft_number=3, reject=True)
        d.act('InspectWritingPad', investigator=r, check_id='late', reject=True)
        assert d.read('NextMorning', investigator=r)[0]['effective_draft'] == 0
        assert d.read('Tabletop', investigator=r)[0]['carbon_sheets'] == 0
