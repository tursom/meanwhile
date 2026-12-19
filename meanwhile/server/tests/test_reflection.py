"""昨日的指纹：隔室递词，正副钟对照。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_reflection_direction_and_verdict():
    with ephemeral_server() as server:
        d = Desk(server, 'reflection', 'investigator')
        r = ref('investigator')
        for view in ('Workshop', 'BlindTestLog', 'Aftermath'):
            assert not d.read(view, investigator=r)
        d.act('CompareFingerprints', investigator=r, check_id='card01', reject=True)
        d.act('Start', author=True, investigator=r, name='纪雪屏')
        d.act('SetUpBlindTest', investigator=r, slip_recipient='靛袖', secret_word='早潮', reject=True)
        check, = d.act('CompareFingerprints', investigator=r, check_id='card01')
        row, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert row['target'] == 55 and 1 <= row['roll'] == check['roll'] <= 100
        assert row['success'] == check['success'] == (row['roll'] <= 55) and row['lost_sanity'] == 0
        room, = d.read('Workshop', investigator=r)
        assert '靛袖相合' in room['fingerprint_comparison'] and room['charge_remaining'] == 5 + int(row['success'])
        d.act('CompareFingerprints', investigator=r, check_id='again', reject=True)
        verdict = dict(investigator=r, employee_id_assignment='两人联署', main_bell='留钟')
        for i, (who, bell, word, blue, white) in enumerate([
            ('靛袖', '静默', '青李', '青李', ''),
            ('靛袖', '正钟', '黄杏', '黄杏', '黄杏'),
            ('白袖', '正钟', '苦橙', '', '苦橙'),
        ]):
            d.act('SetUpBlindTest', investigator=r, slip_recipient=who, secret_word=word)
            d.act('SetUpBlindTest', investigator=r, slip_recipient=who, secret_word='掉包', reject=True)
            d.act('SignRuling', **verdict, reject=True)
            assert len(d.read('BlindTestLog', investigator=r)) == i
            result, = d.act('UnsealAnswers', investigator=r, test_condition=bell)
            assert result == d.read('BlindTestLog', investigator=r)[-1]
            assert (result['indigo_sleeve_answer'], result['white_sleeve_answer']) == (blue, white)
            if i == 0:
                d.act('SignRuling', **verdict, reject=True)
        d.act('SignRuling', **verdict)
        end, = d.read('Aftermath', investigator=r)
        assert '平分' in end['livelihood'] and '靛袖' in end['memory']
        assert ('船离了岸' in end['night_ferry']) == row['success']
        d.act('SetUpBlindTest', investigator=r, slip_recipient='白袖', secret_word='尾声', reject=True)
        d.act('SignRuling', **verdict, reject=True)


def test_reflection_last_charge():
    with ephemeral_server() as server:
        d = Desk(server, 'reflection', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='纪雪屏')
        d.act('CompareFingerprints', investigator=r, check_id='print')
        n = d.read('Workshop', investigator=r)[0]['charge_remaining']
        for i in range(n - 1):
            d.act('SetUpBlindTest', investigator=r, slip_recipient='靛袖', secret_word=str(i))
            if i == n - 2:
                d.act('UnsealAnswers', investigator=r, test_condition='正钟', reject=True)
            result, = d.act('UnsealAnswers', investigator=r, test_condition='副钟' if i == 0 else '静默')
            assert result['white_sleeve_answer'] == '' and result['trial_number'] == i + 1
        d.act('SetUpBlindTest', investigator=r, slip_recipient='靛袖', secret_word='多一张', reject=True)
        d.act('SignRuling', investigator=r, employee_id_assignment='封存工号', main_bell='拆簧')
        end, = d.read('Aftermath', investigator=r)
        assert '托管' in end['livelihood'] and '换钟' in end['night_ferry']
