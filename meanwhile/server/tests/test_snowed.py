"""白夜客栈：口供补足窗下线索，或用两次不同的试步洗清嫌疑。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_snowed_coal_and_testimony():
    with ephemeral_server() as server:
        d = Desk(server, 'snowed', 'investigator')
        r = ref('investigator')
        for view in ('NightLedger', 'WhiteTilesAndSnow', 'Daybreak'):
            assert not d.read(view, investigator=r)
        d.act('QuestionTablemate', investigator=r, interviewee='罗婆', reject=True)
        d.act('Start', author=True, investigator=r, name='池霁川')
        d.act('AddCharcoal', investigator=r, reject=True)
        d.act('QuestionTablemate', investigator=r, interviewee='罗婆')
        d.act('QuestionTablemate', investigator=r, interviewee='罗婆', reject=True)
        d.act('TestFootsteps', investigator=r, stomp_count=3)
        d.act('KeepVigil', investigator=r, seating='让出我的座', reject=True)
        roll, = d.act('InspectSnowTracks', investigator=r, check_id='lowwindow')
        check, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert check['target'] == 55 and 1 <= check['roll'] == roll['roll'] <= 100
        assert check['success'] == ('蓝绳' in d.read('NightLedger', investigator=r)[0]['below_window']) == (roll['roll'] <= 55)
        d.act('KeepVigil', investigator=r, seating='举证同坐', reject=True)
        if not check['success']:
            d.act('InspectInstrumentCase', investigator=r, reject=True)
            d.act('QuestionTablemate', investigator=r, interviewee='邵准')
            d.act('InspectInstrumentCase', investigator=r, reject=True)
        d.act('AddCharcoal', investigator=r)
        d.act('InspectInstrumentCase', investigator=r)
        d.act('InspectInstrumentCase', investigator=r, reject=True)
        fire, = d.read('NightLedger', investigator=r)
        assert fire['stove_heat'] == (3 if check['success'] else 2) and fire['charcoal_baskets'] == 2
        d.act('KeepVigil', investigator=r, seating='举证同坐')
        end, = d.read('Daybreak', investigator=r)
        assert '撤了' in end['by_the_door'] and '煮粥' in end['breakfast'] and '认了' in end['instrument_sound']
        d.act('AddCharcoal', investigator=r, reject=True)
        d.act('KeepVigil', investigator=r, seating='让闻杏坐门边', reject=True)
        assert d.read('NightLedger', investigator=r) == [fire]


def test_snowed_repeat_with_different_rhythm():
    with ephemeral_server() as server:
        d = Desk(server, 'snowed', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='池霁川')
        d.act('TestFootsteps', investigator=r, stomp_count=1)
        d.act('InspectSnowTracks', investigator=r, check_id='one')
        assert not d.read('WhiteTilesAndSnow', investigator=r)[0]['sufficient_evidence']
        d.act('TestFootsteps', investigator=r, stomp_count=4, reject=True)
        d.act('AddCharcoal', investigator=r)
        d.act('TestFootsteps', investigator=r, stomp_count=1, reject=True)
        d.act('TestFootsteps', investigator=r, stomp_count=4)
        d.act('InspectSnowTracks', investigator=r, check_id='four')
        tracks, = d.read('WhiteTilesAndSnow', investigator=r)
        assert (tracks['previous_snow_tracks'], tracks['current_snow_tracks'], tracks['pending_hall_test']) == (1, 4, 0)
        assert tracks['sufficient_evidence'] and len(d.read('rules.investigation.CheckHistory', investigator=r)) == 2
        d.act('KeepVigil', investigator=r, seating='举证同坐')
        end, = d.read('Daybreak', investigator=r)
        assert '热水' in end['breakfast'] and '饱嗝' in end['instrument_sound']
