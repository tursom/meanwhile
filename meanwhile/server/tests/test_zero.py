"""零号观测室：暗片与双印、跨轨限位、定轨后果。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def test_zero_delayed_exposure_and_same_tick_proof():
    with ephemeral_server() as server:
        d = Desk(server, 'zero', 'investigator')
        assert all(not d.read(v, investigator=R) for v in ('Monitor', 'EvidenceTable', 'AccidentFile'))
        d.act('AdvanceBeat', investigator=R, reject=True)
        d.act('Start', author=True, investigator=R, name='黄映棠')
        check, = d.act('ReadVestWriting', investigator=R, check_id='vest')
        log, = d.read('rules.investigation.CheckHistory', investigator=R)
        assert 1 <= log['roll'] == check['roll'] <= 100 and log['target'] == 55
        assert ('快挡' in d.read('Monitor', investigator=R)[0]['vest_writing']) == (log['roll'] <= 55)
        d.act('ReadVestWriting', investigator=R, check_id='again', reject=True)
        d.act('FinalizeTracks', investigator=R, choice='甲', reject=True)
        d.act('ProcessFilm', investigator=R, operation='封甲', reject=True)
        d.act('ProcessFilm', investigator=R, operation='封乙')
        d.act('ProcessFilm', investigator=R, operation='显影', reject=True)
        d.act('PressRuler', investigator=R, technique='拓印')
        d.act('SwitchFeed', investigator=R, selected_feed='乙')
        d.act('PressRuler', investigator=R, technique='拓印')
        d.act('SwitchFeed', investigator=R, selected_feed='黑屏')
        d.act('PressRuler', investigator=R, technique='下销', reject=True)
        for _ in range(3):
            d.act('AdvanceBeat', investigator=R)
        assert d.read('EvidenceTable', investigator=R)[0]['photo_height'] == -1
        d.act('ProcessFilm', investigator=R, operation='封甲', reject=True)
        d.act('ProcessFilm', investigator=R, operation='显影')
        p, = d.read('EvidenceTable', investigator=R)
        assert p['imprint_beat_a'] == p['imprint_beat_b'] == p['photo_beat'] == 0 and p['photo_source'] == '乙'
        assert (p['imprint_height_a'], p['imprint_height_b'], p['photo_height']) == (2, 10, 10)
        d.act('SwitchFeed', investigator=R, selected_feed='乙')
        assert d.read('Monitor', investigator=R)[0]['live_height'] == 7
        d.act('SwitchFeed', investigator=R, selected_feed='甲')
        d.act('AdvanceBeat', investigator=R)
        d.act('FinalizeTracks', investigator=R, choice='兼容')
        end, = d.read('AccidentFile', investigator=R)
        assert end['final_height_a'] == end['final_height_b'] == 6 and '两人' in end['shaft_exit'] and '停用' in end['corroborating_evidence']
        d.act('AdvanceBeat', investigator=R, reject=True)
        d.act('SwitchFeed', investigator=R, selected_feed='乙', reject=True)
        d.act('FinalizeTracks', investigator=R, choice='乙', reject=True)
        assert d.read('Monitor', investigator=R)[0]['power_left'] == 2


@pytest.mark.parametrize('method,choice,height,result', [
    ('下销', '兼容', 6, '两人'), ('拓印', '兼容', 12, '错层'),
    ('拓印', '甲', 12, '顶缓冲'), ('拓印', '乙', 12, '平层'),
])
def test_zero_pin_catches_fast_car_across_tracks(method, choice, height, result):
    with ephemeral_server() as server:
        d = Desk(server, 'zero', 'investigator')
        d.act('Start', author=True, investigator=R, name='黄映棠')
        for tick in range(1, 9):
            if tick in (2, 4, 5):
                d.act('SwitchFeed', investigator=R, selected_feed={2: '黑屏', 4: '甲', 5: '乙'}[tick])
            if tick == 5:
                d.act('PressRuler', investigator=R, technique=method)
                d.act('SwitchFeed', investigator=R, selected_feed='黑屏')
            d.act('AdvanceBeat', investigator=R)
        d.act('AdvanceBeat', investigator=R, reject=True)
        d.act('SwitchFeed', investigator=R, selected_feed='乙', reject=True)
        d.act('FinalizeTracks', investigator=R, choice=choice)
        end, = d.read('AccidentFile', investigator=R)
        assert (end['final_height_a'], end['final_height_b']) == (height, 6)
        assert result in end['shaft_exit'] and '失误' in end['corroborating_evidence']
