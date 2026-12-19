"""双盲星图：封存、换席、同读与不可逆的末次采样。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_parallax_blind_crossover():
    with ephemeral_server() as server:
        d = Desk(server, 'parallax', 'investigator')
        r = ref('investigator')
        assert not d.read('BlindedReadings', investigator=r) and not d.read('NightLog', investigator=r)
        d.act('TraceFirstFrame', investigator=r, check_id='trace', reject=True)
        d.act('Start', author=True, investigator=r, name='季闻溪')
        d.act('ObserveTogether', investigator=r, pairing='双苓', reject=True)
        receipt, = d.act('TraceFirstFrame', investigator=r, check_id='trace')
        row, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert row['target'] == 55 and 1 <= row['roll'] == receipt['roll'] <= 100
        assert row['success'] == (row['roll'] <= 55) == ('早四毫秒' in d.read('NightLog', investigator=r)[0]['previous_report'])
        d.act('TraceFirstFrame', investigator=r, check_id='another', reject=True)
        d.act('SealPredictions', investigator=r, forward_prediction='东早', reverse_prediction='东晚', same_reader_prediction='齐平')
        d.act('ObserveTogether', investigator=r, pairing='贺苓')
        d.act('SealPredictions', investigator=r, forward_prediction='齐平', reverse_prediction='齐平', same_reader_prediction='齐平', reject=True)
        d.act('ObserveTogether', investigator=r, pairing='贺苓', reject=True)
        d.act('ObserveTogether', investigator=r, pairing='苓贺')
        d.act('UnblindResults', investigator=r, reject=True)
        d.act('ObserveTogether', investigator=r, pairing='双苓')
        for entry in d.read('BlindedReadings', investigator=r):
            assert entry['east_offset_ms'] is entry['west_offset_ms'] is entry['observed_order'] is None
        d.act('WatchPrimaryStar', investigator=r, first_reader='沈苓', window_shift_ms=-4, reject=True)
        d.act('UnblindResults', investigator=r)
        table = d.read('BlindedReadings', investigator=r)
        assert [(x['east_offset_ms'], x['west_offset_ms']) for x in table] == [(4, -4), (-4, 4), (-4, -4)]
        assert all(x['prediction'] == x['observed_order'] for x in table)
        d.act('ObserveTogether', investigator=r, pairing='双贺', reject=True)
        d.act('WatchPrimaryStar', investigator=r, first_reader='沈苓', window_shift_ms=-4)
        log, = d.read('NightLog', investigator=r)
        assert '全中' in log['research_conclusion'] and '都录到' in log['final_report']
        d.act('WatchPrimaryStar', investigator=r, first_reader='撤镜', window_shift_ms=0, reject=True)


def test_parallax_fourth_star_salvages_bad_prediction():
    with ephemeral_server() as server:
        d = Desk(server, 'parallax', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='季闻溪')
        d.act('SealPredictions', investigator=r, forward_prediction='齐平', reverse_prediction='齐平', same_reader_prediction='齐平')
        for pair in ['双苓', '双贺', '贺苓', '苓贺']:
            d.act('ObserveTogether', investigator=r, pairing=pair)
        d.act('UnblindResults', investigator=r)
        assert d.read('BlindedReadings', investigator=r)[1]['west_offset_ms'] == 4
        d.act('WatchPrimaryStar', investigator=r, first_reader='撤镜', window_shift_ms=4, reject=True)
        d.act('WatchPrimaryStar', investigator=r, first_reader='贺鸣', window_shift_ms=-4)
        log, = d.read('NightLog', investigator=r)
        assert '试用' in log['research_conclusion'] and '错过' in log['final_report']
