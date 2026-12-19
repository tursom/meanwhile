"""同一人两次回到门房案；铜片的去向决定下一代能交什么卷。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


@pytest.mark.parametrize('ticket,box', [('剪票', '薪匣'), ('封筒', '薪匣'), ('封筒', '帖匣')])
def test_heirloom_two_dates_one_file(ticket, box):
    with ephemeral_server() as server:
        d = Desk(server, 'heirloom', 'investigator')
        r = ref('investigator')

        def act(op, **args):
            return d.act(op, investigator=r, **args)

        def read(view):
            row, = d.read(view, investigator=r)
            return row

        def probe(chapter, hole, shadow):
            act('ProbeShuttle', primary_hole=hole)
            row = read('ShuttleDial')
            assert row['chapter'] == chapter and row['shadow_hole'] == row['missing_tooth'] == shadow
            assert row['scene'].startswith('1994' if chapter % 2 else '2026')
            scenes = {'门房': 'gatehouse', '寄存所': 'depository', '合样间': 'sample_matching_room', '礼堂': 'assembly_hall'}
            field = scenes[row['scene'].split()[1]]
            assert read('FamilyFile')[field] == row['shuttle_response']

        for view in ('ShuttleDial', 'FamilyFile', 'ReviewOutcome'):
            assert not d.read(view, investigator=r)
        act('ProbeShuttle', primary_hole=5, reject=True)
        act('Start', author=True, name='蔺小满')
        act('SubmitCaseFile', method='封存', reject=True)
        act('ProbeShuttle', primary_hole=5, reject=True)
        check, = act('InspectAshes', check_id='ash')
        record = read('rules.investigation.CheckHistory')
        assert 1 <= record['roll'] == check['roll'] <= 100
        assert record['target'] == 55 and check['success'] == (record['roll'] <= 55)
        pieces = 2 + int(check['success'])
        act('InspectAshes', check_id='again', reject=True)
        act('ProbeShuttle', primary_hole=0, reject=True)
        act('ProbeShuttle', primary_hole=1)
        assert read('ShuttleDial')['shadow_hole'] == 3 and not read('FamilyFile')['gatehouse']
        act('SecureBellCylinder', method=ticket, reject=True)
        probe(1, 5, 1)
        act('ProbeShuttle', primary_hole=1)
        assert read('ShuttleDial')['spacers'] == pieces and '四下铃' in read('FamilyFile')['gatehouse']
        act('SecureBellCylinder', method=ticket)
        price = 0 if ticket == '剪票' else 2
        assert read('FamilyFile')['spacers_to_open_wage_box'] == price
        act('MakePact', duplicate_copy='焚联', reject=True)
        probe(2, 6, 4)
        act('OpenBox', choice=box)
        left = pieces - int(ticket == '剪票') - (price if box == '薪匣' else 0)
        assert read('ShuttleDial')['spacers'] == left
        act('OpenBox', choice=box, reject=True)
        probe(3, 4, 6)
        if not left:
            act('MakePact', duplicate_copy='存联', reject=True)
        act('MakePact', duplicate_copy='存联' if box == '帖匣' else '焚联')
        act('SubmitCaseFile', method='具名', reject=True)
        probe(4, 4, 2)
        if box == '帖匣':
            act('SubmitCaseFile', method='实证复核', reject=True)
            act('SubmitCaseFile', method='退经')
            assert read('ShuttleDial')['spacers'] == left - 2
            assert '晚安' in read('ReviewOutcome')['two_families']
        else:
            act('SubmitCaseFile', method='退经', reject=True)
            if ticket == '剪票':
                assert read('FamilyFile')['evidence_count'] == 2
                act('SubmitCaseFile', method='实证复核')
                assert '补发抚恤' in read('ReviewOutcome')['four_workers']
            else:
                act('SubmitCaseFile', method='实证复核', reject=True)
                act('SubmitCaseFile', method='具名')
                assert '另案' in read('ReviewOutcome')['follow_up_inquiry']
        act('SubmitCaseFile', method='封存', reject=True)
        act('ProbeShuttle', primary_hole=1, reject=True)
