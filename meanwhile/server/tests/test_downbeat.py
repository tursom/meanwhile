"""无声的返场：差分监听、私下联签与播出许可。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_downbeat_cut_at_double_click():
    with ephemeral_server() as server:
        d = Desk(server, 'downbeat', 'investigator')
        r = ref('investigator')
        for view in ('Countdown', 'TrackSheet', 'CurtainUp'):
            assert not d.read(view, investigator=r)
        d.act('TalkPrivately', investigator=r, band_member='键盘', reject=True)
        d.act('Start', author=True, investigator=r, name='何沐弦')
        check, = d.act('InspectPatchCables', investigator=r, check_id='gain01')
        row, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert row['target'] == 55 and row['lost_sanity'] == 0
        assert row['success'] == check['success'] == (row['roll'] <= 55)
        assert ('+2' in d.read('Countdown', investigator=r)[0]['gain_label']) == row['success']
        d.act('InspectPatchCables', investigator=r, check_id='gain02', reject=True)
        d.act('TalkPrivately', investigator=r, band_member='键盘')
        d.act('HandOverConsole', investigator=r, talkback_track='封存', reject=True)
        d.act('TestMix', investigator=r, vocals='正送', keys='正送', drums='正送')
        d.act('HandOverConsole', investigator=r, talkback_track='整轨公开', reject=True)
        d.act('TestMix', investigator=r, vocals='静音', keys='正送', drums='反相')
        d.act('ReviewEdit', investigator=r, reject=True)
        d.act('TestMix', investigator=r, vocals='正送', keys='反相', drums='静音')
        mixes = d.read('TrackSheet', investigator=r)
        assert [(m['lighting_cue_level'], m['speech_level']) for m in mixes] == [(0, 0), (0, 3), (3, 0)]
        assert '退学' in mixes[1]['headphone_output'] and '双击' in mixes[2]['headphone_output']
        d.act('HandOverConsole', investigator=r, talkback_track='剪段公开', reject=True)
        d.act('ReviewEdit', investigator=r)
        d.act('HandOverConsole', investigator=r, talkback_track='剪段公开')
        assert '合作展演' in d.read('CurtainUp', investigator=r)[0]['onstage']
        d.act('TalkPrivately', investigator=r, band_member='主唱', reject=True)
        d.act('HandOverConsole', investigator=r, talkback_track='整轨公开', reject=True)
        assert d.read('Countdown', investigator=r)[0]['slots_remaining'] == 1


def test_downbeat_last_slot_preserves_a_conversation_and_sealing():
    with ephemeral_server() as server:
        d = Desk(server, 'downbeat', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='何沐弦')
        d.act('TestMix', investigator=r, vocals='静音', keys='静音', drums='静音', reject=True)
        for _ in range(6):
            d.act('TestMix', investigator=r, vocals='静音', keys='反相', drums='正送')
        assert [m['speech_level'] for m in d.read('TrackSheet', investigator=r)] == [-3] * 6
        d.act('TestMix', investigator=r, vocals='正送', keys='反相', drums='静音', reject=True)
        d.act('HandOverConsole', investigator=r, talkback_track='封存', reject=True)
        d.act('TalkPrivately', investigator=r, band_member='主唱')
        d.act('TalkPrivately', investigator=r, band_member='键盘', reject=True)
        d.act('HandOverConsole', investigator=r, talkback_track='封存')
        assert '复议' in d.read('CurtainUp', investigator=r)[0]['backstage']
