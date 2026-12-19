"""梨园休养所：口述跟砧走，落款与记忆分别结算。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_orchard_two_voices_one_source():
    with ephemeral_server() as server:
        d = Desk(server, 'orchard', 'investigator')
        r = ref('investigator')
        for view in ('GraftingBench', 'InterviewLog', 'ShiftHandover', 'rules.investigation.Profile', 'rules.investigation.CheckHistory'):
            assert d.read(view, investigator=r) == []
        d.act('InspectRegister', investigator=r, check_id='ledger', reject=True)
        d.act('Start', author=True, investigator=r, name='秦泊秋')
        d.act('GraftAndInterview', investigator=r, interviewee='阮苇', grafted_to='北砧', reject=True)
        check, = d.act('InspectRegister', investigator=r, check_id='ledger')
        d.act('InspectRegister', investigator=r, check_id='again', reject=True)
        row, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert row['target'] == 55 and 1 <= row['roll'] == check['roll'] <= 100
        assert row['success'] == check['success'] == (check['roll'] <= 55)
        desk, = d.read('GraftingBench', investigator=r)
        assert '阮菱领燕票' in desk['gate_register'] and desk['damp_cloths'] == (4 if row['success'] else 3)
        for name in ('阮苇', '阮菱'):
            d.act('GraftAndInterview', investigator=r, interviewee=name, grafted_to='南砧')
        d.act('NameBedsideWitness', investigator=r, bedside_witness='阮菱', reject=True)
        north, = d.act('GraftAndInterview', investigator=r, interviewee='阮苇', grafted_to='北砧')
        a, b, c = d.read('InterviewLog', investigator=r)
        assert a['testimony'] == b['testimony'] != c['testimony'] and c == north
        assert d.read('GraftingBench', investigator=r)[0]['damp_cloths'] == desk['damp_cloths'] - 3
        d.act('NameBedsideWitness', investigator=r, bedside_witness='阮菱')
        end, = d.read('ShiftHandover', investigator=r)
        assert '交给阮菱' in end['ferry_shift'] and '各自' in end['sisters']
        d.act('LeaveUnresolved', investigator=r, reject=True)
        d.act('GraftAndInterview', investigator=r, interviewee='阮菱', grafted_to='北砧', reject=True)


def test_orchard_exhausted_single_source_can_still_close():
    with ephemeral_server() as server:
        d = Desk(server, 'orchard', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='秦泊秋')
        d.act('InspectRegister', investigator=r, check_id='roots')
        d.act('LeaveUnresolved', investigator=r, reject=True)
        for i in range(d.read('GraftingBench', investigator=r)[0]['damp_cloths']):
            d.act('GraftAndInterview', investigator=r, interviewee=('阮苇', '阮菱')[i % 2], grafted_to='北砧')
        d.act('GraftAndInterview', investigator=r, interviewee='阮苇', grafted_to='南砧', reject=True)
        d.act('LeaveUnresolved', investigator=r)
        end, = d.read('ShiftHandover', investigator=r)
        assert '另招' in end['ferry_shift'] and '谁也想不起' in end['sisters']
        d.act('LeaveUnresolved', investigator=r, reject=True)
