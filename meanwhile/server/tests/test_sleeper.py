"""最后一班卧铺车：钩不跟人，下一趟交杯却认人。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


who = dict(investigator=ref('investigator'))


def test_sleeper_counterexamples_and_original_voice():
    with ephemeral_server() as server:
        d = Desk(server, 'sleeper', 'investigator')
        assert not d.read('NightWatch', **who) and not d.read('RollCallLog', **who)
        d.act('PassMarker', reject=True, **who)
        d.act('Start', author=True, name='闻梨', **who)
        check, = d.act('InspectCup', check_id='cupprint', **who)
        record, = d.read('rules.investigation.CheckHistory', **who)
        assert record['target'] == 55 and record['roll'] == check['roll']
        assert record['success'] == check['success'] == (record['roll'] <= 55)
        assert ('七下' if check['success'] else '蓝粉') in d.read('NightWatch', **who)[0]['cup_base_clue']
        d.act('SwapBerths', first_berth='七上', second_berth='六上', reject=True, **who)
        d.act('PassMarker', **who)
        d.act('InspectCup', check_id='again', reject=True, **who)
        d.act('SwapBerths', first_berth='七上', second_berth='六上', **who)
        route, = d.act('TraceCup', destination_hook='六下', **who)
        assert route == dict(original_hook='七下', destination_hook='六下')
        d.act('PassMarker', **who)
        d.act('WakePassenger', passenger='白穗', reject=True, **who)
        d.act('WakePassenger', passenger='严苗', **who)
        d.act('WakePassenger', passenger='岑玉', reject=True, **who)
        d.act('PassMarker', **who)
        d.act('SwapBerths', first_berth='六下', second_berth='七下', **who)
        d.act('PassMarker', **who)
        assert d.read('NightWatch', **who)[0]['cup_berth'] == '七下'
        d.act('PassMarker', reject=True, **who)
        d.act('WakePassenger', passenger='严苗', **who)
        d.act('SwapBerths', first_berth='七上', second_berth='六上', **who)
        d.act('SetClip', berth='六上', wiring='留声', **who)
        d.act('SetClip', berth='七上', wiring='回送', reject=True, **who)
        d.act('PassMarker', **who)
        rows = d.read('RollCallLog', **who)
        assert [(r['ringing_berth'], r['name_called'], r['water_mark']) for r in rows] == [
            ('六下', '岑秋', ''), ('六下', '严苗', '七上'), ('七上', '岑玉', ''),
            ('六上', '岑玉', ''), ('七下', '白穗', '')]
        assert rows[0]['upper_seven'] == '岑秋' and rows[1]['upper_seven'] == '严苗'
        state, = d.read('NightWatch', **who)
        assert '末次交班' in state['outcome'] and not state['permanent_loss'] and state['smelling_salts'] == 0
        d.act('PassMarker', reject=True, **who)
        d.act('TraceCup', destination_hook='六上', reject=True, **who)


@pytest.mark.parametrize('berth,wiring,permanent_loss', [('七上', '回送', ''), ('七上', '留声', '岑秋'), ('六下', '留声', '夜签忘声栏全员')])
def test_sleeper_last_clamp(berth, wiring, permanent_loss):
    with ephemeral_server() as server:
        d = Desk(server, 'sleeper', 'investigator')
        d.act('Start', author=True, name='闻梨', **who)
        d.act('SetClip', berth=berth, wiring=wiring, reject=True, **who)
        for _ in range(2):
            d.act('WakePassenger', passenger='陆照', **who)
            d.act('PassMarker', **who)
        assert d.read('NightWatch', **who)[0]['cup_recipient'] == '陆照'
        d.act('WakePassenger', passenger='严苗', reject=True, **who)
        d.act('PassMarker', **who)
        third = d.read('RollCallLog', **who)[2]
        assert (third['planned_recipient'], third['cup_recipient'], third['ringing_berth']) == ('严苗', '陆照', '七下')
        d.act('PassMarker', **who)
        d.act('SetClip', berth=berth, wiring=wiring, **who)
        d.act('SwapBerths', first_berth='六上', second_berth='七上', reject=True, **who)
        d.act('PassMarker', **who)
        state, = d.read('NightWatch', **who)
        assert state['outcome'] and state['permanent_loss'] == permanent_loss
        d.act('InspectCup', check_id='late', reject=True, **who)
