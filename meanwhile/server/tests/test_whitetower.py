"""白塔疗养院：同一台印机，遮名与阻断空框是同一个动作。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_whitetower_private_handoff():
    with ephemeral_server() as server:
        d = Desk(server, 'whitetower', 'investigator')
        r = ref('investigator')
        assert not d.read('ThreeWings', investigator=r) and not d.read('ClockRoom', investigator=r)
        d.act('SoundChime', investigator=r, reject=True)
        d.act('Start', author=True, investigator=r, name='乔闻溪')
        assert sum(x['headcount'] for x in d.read('ThreeWings', investigator=r)) + 1 == 36
        d.act('TalkToWitness', investigator=r, selected_wing='东', topic='出示走纸证据', reject=True)
        check, = d.act('InspectIndentations', investigator=r, check_id='wax')
        assert check['success'] == (check['roll'] <= check['target'] == 55)
        assert d.read('ClockRoom', investigator=r)[0]['work_slots'] == (2 if check['success'] else 1)
        d.act('InspectIndentations', investigator=r, check_id='again', reject=True)
        slip, = d.act('SetType', investigator=r, selected_wing='西', type_block='空框', test_run=True)
        assert (slip['paper_route'], slip['without_sleeve']) == ('西出东收', '自行判断')
        d.act('TalkToWitness', investigator=r, selected_wing='东', topic='出示走纸证据')
        d.act('SoundChime', investigator=r)
        east, _, west = d.read('ThreeWings', investigator=r)
        assert east['names_folded_away'] and east['perceived_role'] == west['heading'] == '医生'
        for wing in ('西', '东'):
            d.act('SetType', investigator=r, selected_wing=wing, type_block='空框', test_run=False)
        d.act('MoveSleeve', investigator=r, position='东', reject=True)
        d.act('SoundChime', investigator=r)
        east, south, west = d.read('ThreeWings', investigator=r)
        assert east['actual_role'] == '病人' and east['perceived_role'] == '自行判断' and not east['name_exposure']
        assert east['last_reply'] == '能把名字也挡住吗？'
        assert south['heading'] == '空框' and west['perceived_role'] == '医生'
        for wing in ('南', '西'):
            d.act('MoveSleeve', investigator=r, position=wing)
            d.act('SoundChime', investigator=r)
        assert not any(x['name_exposure'] for x in d.read('ThreeWings', investigator=r))
        d.act('HandOverShift', investigator=r, disposition='递交匿名样张')
        clock, = d.read('ClockRoom', investigator=r)
        assert not clock['people_still_bound'] and not clock['people_exposed'] and '监察' in clock['case_resolution']
        assert '挥挥手' in clock['morning_scene']
        d.act('HandOverShift', investigator=r, disposition='封存', reject=True)
        d.act('TalkToWitness', investigator=r, selected_wing='东', topic='称谓', reject=True)


def test_whitetower_cover_holds_belief_and_signature_returns():
    with ephemeral_server() as server:
        d = Desk(server, 'whitetower', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='乔闻溪')
        d.act('HandOverShift', investigator=r, disposition='封存', reject=True)
        d.act('SetType', investigator=r, selected_wing='西', type_block='空框', test_run=False)
        d.act('SetType', investigator=r, selected_wing='东', type_block='护士', test_run=False)
        d.act('SoundChime', investigator=r)
        answer, = d.act('TalkToWitness', investigator=r, selected_wing='东', topic='称谓')
        assert answer['reply'] == '叫我谷青吧。'
        d.act('SoundChime', investigator=r)
        d.act('MoveSleeve', investigator=r, position='西')
        d.act('SoundChime', investigator=r)
        assert d.read('ThreeWings', investigator=r)[2]['heading'] == '医生'
        d.act('SoundChime', investigator=r)
        east, south, west = d.read('ThreeWings', investigator=r)
        assert [east['name_exposure'], south['name_exposure'], west['name_exposure']] == [11, 12, 0]
        assert east['perceived_role'] == '医生' and east['last_reply'] == answer['reply']
        assert south['perceived_role'] == '护士' and south['forced_imprints'] == 4
        assert west['forced_imprints'] == 2 and d.read('ClockRoom', investigator=r)[0]['people_still_bound'] == 35
        d.act('SoundChime', investigator=r, reject=True)
        d.act('HandOverShift', investigator=r, disposition='递交匿名样张', reject=True)
        d.act('HandOverShift', investigator=r, disposition='封存')
        clock, = d.read('ClockRoom', investigator=r)
        assert '封存' in clock['case_resolution'] and clock['people_exposed'] == 23 and '照抄' in clock['morning_scene']
