"""《井下无风》：同一名调查员的营地钟、井表和共用检定簿。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


ACTOR = ref('investigator')


def start(server, opening='降落红土', **custom):
    desk = Desk(server, 'pilbara', 'investigator')
    assert not desk.read('FieldStatus', investigator=ACTOR)
    form = dict(investigator=ACTOR, opening=opening, name='陆沉', age=29, occupation='矿业安全审计员', sanity=65, spot=55,
                listen=50, geology_and_engineering=45, personality_traits=dict(t='list', v=[]), extra_equipment=dict(t='list', v=[]), additional_notes='', dylan_present=True)
    desk.act('CheckIn', author=True, **(form | custom))
    return desk


def read(desk, view='FieldStatus'):
    row, = desk.read(view, investigator=ACTOR)
    return row


@pytest.mark.parametrize('steps', [(61,), (2, 27, 1, 31)])
def test_pilbara_heat_water_and_seal(steps):
    with ephemeral_server() as server:
        d = start(server)
        site = read(d)
        assert (site['day_number'], site['hour'], site['minute'], site['location']) == (1, 17, 40, '停机坪')
        assert (site['stamina'], site['hydration'], site['stress'], site['temporal_displacement']) == (86, 72, 15, 0)
        assert read(d, 'ShaftReadings') == dict(seal_integrity=68, pressure_difference=-8, basis='初测')
        d.act('AdvanceTime', investigator=ACTOR, minutes=0, temperature_celsius=41, lying_down=False, reject=True)
        for minutes in steps:
            d.act('AdvanceTime', investigator=ACTOR, minutes=minutes, temperature_celsius=41, lying_down=False)
        site = read(d)
        assert (site['hour'], site['minute'], site['stamina'], site['hydration']) == (18, 41, 79, 66)
        assert read(d, 'ShaftReadings')['pressure_difference'] == -10
        d.act('ReassessSeal', investigator=ACTOR, seal_integrity=70, basis='第二次回波')
        d.act('AdvanceTime', investigator=ACTOR, minutes=359, temperature_celsius=27, lying_down=False)
        assert read(d)['hydration'] == 30 and not read(d)['dehydrated'] and read(d, 'ShaftReadings')['pressure_difference'] == -10
        alarm, = d.act('AdvanceTime', investigator=ACTOR, minutes=30, temperature_celsius=27, lying_down=False)
        assert alarm['newly_dehydrated'] and read(d)['dehydrated'] and read(d)['day_number'] == 2
        d.act('DrinkWater', investigator=ACTOR)
        assert read(d)['hydration'] == 52 and not read(d)['dehydrated']
        d.act('ReassessSeal', investigator=ACTOR, seal_integrity=69, basis='边缘又裂开了')
        d.act('AdvanceTime', investigator=ACTOR, minutes=4320, temperature_celsius=36, lying_down=False)
        assert read(d, 'ShaftReadings')['pressure_difference'] == -45 and read(d)['hydration'] == read(d)['stamina'] == 0


def test_pilbara_night_shift_disagreement_and_cage():
    with ephemeral_server() as server:
        d = start(server, '夜班哨声', dylan_present=False, extra_equipment=dict(t='list', v=[dict(t='str', v='录音笔')]))
        site = read(d)
        assert (site['day_number'], site['hour'], site['minute'], site['location']) == (2, 2, 15, '宿舍')
        assert (site['stamina'], site['hydration'], site['stress'], site['temporal_displacement']) == (68, 64, 42, 15)
        assert read(d, 'ShaftReadings') == dict(seal_integrity=52, pressure_difference=-24, basis='初测')
        assert read(d, 'Briefing')['extra_equipment'] == ['录音笔']
        for minutes in (4, 6):
            d.act('AdvanceTime', investigator=ACTOR, minutes=minutes, temperature_celsius=24, lying_down=True)
        d.act('RegainComposure', investigator=ACTOR)
        d.act('DrinkWater', investigator=ACTOR)
        d.act('DrinkWater', investigator=ACTOR)
        d.act('DrinkWater', investigator=ACTOR, reject=True)
        assert (read(d)['stamina'], read(d)['stress'], read(d)['hydration']) == (78, 22, 100)
        for source, words in [('米克', '先找汤米'), ('万斯', '不能再等'), ('迪伦', '没听见')]:
            d.act('AddFieldNote', investigator=ACTOR, page_id=source, source=source, topic='封井', original_text=words, reject=source == '迪伦')
        assert [r['original_text'] for r in d.read('TestimonyAndEvidence', investigator=ACTOR)] == ['先找汤米', '不能再等']
        d.act('Move', investigator=ACTOR, destination='裂隙腔', reject=True)
        for place in ['广场', '钻台', '罐笼']:
            d.act('Move', investigator=ACTOR, destination=place)
        assert read(d, 'SiteSurvey')['location'] == '罐笼'
        d.act('VerifyRequirement', investigator=ACTOR, requirement='无线电', requirement_met=True)
        for item in ['绞车权限', '强光', '无线电']:
            if item != '绞车权限':
                d.act('VerifyRequirement', investigator=ACTOR, requirement=item, requirement_met=False)
            d.act('Move', investigator=ACTOR, destination='裂隙腔', reject=True)
            d.act('VerifyRequirement', investigator=ACTOR, requirement=item, requirement_met=True)
        d.act('Move', investigator=ACTOR, destination='裂隙腔')
        assert read(d)['location'] == '裂隙腔' and read(d)['elapsed_minutes'] == 10
        d.act('VerifyRequirement', investigator=ACTOR, requirement='无线电', requirement_met=False)
        d.act('Move', investigator=ACTOR, destination='罐笼')


def test_pilbara_d100_uses_pre_roll_scores_and_preserves_history():
    with ephemeral_server() as server:
        d = start(server, '夜班哨声', spot=83, listen=21, geology_and_engineering=57, sanity=35)
        for trace, flash in [('触碰岩芯', False), ('读反写笔记', True), ('目睹浮雕', False)]:
            result, = d.act('RecordExposure', investigator=ACTOR, trigger=trace)
            assert result['flashback_triggered'] is flash
        assert read(d)['temporal_displacement'] == 60 and read(d)['flashback']
        expected = []
        for skill, target in [('侦查', 83), ('聆听', 21), ('地质与工程', 57)]:
            receipts = d.act('Investigate', investigator=ACTOR, check_id=f'r{len(expected)}', selected_skill=skill, reason='对照原始记录')
            roll = next(r for r in receipts if 'roll' in r)
            assert roll['lost_sanity'] == 0 and roll['target'] == target
            hint = next(r for r in receipts if 'can_reveal_details' in r)
            assert hint['can_reveal_details'] == (roll['roll'] <= target)
            expected.append((skill, target, roll['roll'], 0))
        sanity, stress, drift = 35, 42, 60
        for level, cost, strain in [('轻度', 3, 12), ('重度', 8, 25), ('重度', 8, 25)]:
            receipts = d.act('SanityCheck', investigator=ACTOR, check_id=f'r{len(expected)}', severity=level, reason='风道异响')
            roll = next(r for r in receipts if 'roll' in r)
            failed = roll['roll'] > sanity
            loss = cost if failed else 0
            expected.append(('理智', sanity, roll['roll'], loss))
            sanity -= loss
            stress = min(100, stress + strain * failed)
            drift += 10 if failed and level == '重度' else 0
            site = read(d)
            assert (site['stress'], site['temporal_displacement']) == (stress, drift)
            assert read(d, 'rules.investigation.Profile')['sanity'] == sanity
        history = d.read('rules.investigation.CheckHistory', investigator=ACTOR)
        assert len(history) == len(expected) == read(d, 'rules.investigation.Profile')['count']
        for i, (row, (item, target, points, loss)) in enumerate(zip(history, expected)):
            assert row['check_id'] == ref(f'r{i}')['v'] and row['sequence'] == i + 1
            assert (row['skill'], row['target'], row['roll'], row['lost_sanity']) == (item, target, points, loss)
            assert 1 <= points <= 100 and row['success'] == (points <= target)
