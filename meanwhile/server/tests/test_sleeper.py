"""最后一班卧铺车：钩不跟人，下一趟交杯却认人。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


who = dict(调查员=ref('investigator'))


def test_sleeper_counterexamples_and_original_voice():
    with ephemeral_server() as server:
        d = Desk(server, 'sleeper', 'investigator')
        assert not d.read('值夜', **who) and not d.read('点名簿', **who)
        d.act('过标', reject=True, **who)
        d.act('开局', author=True, 姓名='闻梨', **who)
        check, = d.act('验杯', 单号='cupprint', **who)
        record, = d.read('rules.investigation.记录', **who)
        assert record['目标'] == 55 and record['点数'] == check['点数']
        assert record['成功'] == check['成功'] == (record['点数'] <= 55)
        assert ('七下' if check['成功'] else '蓝粉') in d.read('值夜', **who)[0]['杯底']
        d.act('换铺', 甲='七上', 乙='六上', reject=True, **who)
        d.act('过标', **who)
        d.act('验杯', 单号='again', reject=True, **who)
        d.act('换铺', 甲='七上', 乙='六上', **who)
        route, = d.act('跟杯', 落钩='六下', **who)
        assert route == dict(原钩='七下', 落钩='六下')
        d.act('过标', **who)
        d.act('叫醒', 乘客='白穗', reject=True, **who)
        d.act('叫醒', 乘客='严苗', **who)
        d.act('叫醒', 乘客='岑玉', reject=True, **who)
        d.act('过标', **who)
        d.act('换铺', 甲='六下', 乙='七下', **who)
        d.act('过标', **who)
        assert d.read('值夜', **who)[0]['杯位'] == '七下'
        d.act('过标', reject=True, **who)
        d.act('叫醒', 乘客='严苗', **who)
        d.act('换铺', 甲='七上', 乙='六上', **who)
        d.act('设夹', 铺='六上', 接线='留声', **who)
        d.act('设夹', 铺='七上', 接线='回送', reject=True, **who)
        d.act('过标', **who)
        rows = d.read('点名簿', **who)
        assert [(r['响处'], r['点名'], r['水印']) for r in rows] == [
            ('六下', '岑秋', ''), ('六下', '严苗', '七上'), ('七上', '岑玉', ''),
            ('六上', '岑玉', ''), ('七下', '白穗', '')]
        assert rows[0]['七上'] == '岑秋' and rows[1]['七上'] == '严苗'
        state, = d.read('值夜', **who)
        assert '末次交班' in state['结果'] and not state['永失'] and state['醒盐'] == 0
        d.act('过标', reject=True, **who)
        d.act('跟杯', 落钩='六上', reject=True, **who)


@pytest.mark.parametrize('铺,接线,永失', [('七上', '回送', ''), ('七上', '留声', '岑秋'), ('六下', '留声', '夜签忘声栏全员')])
def test_sleeper_last_clamp(铺, 接线, 永失):
    with ephemeral_server() as server:
        d = Desk(server, 'sleeper', 'investigator')
        d.act('开局', author=True, 姓名='闻梨', **who)
        d.act('设夹', 铺=铺, 接线=接线, reject=True, **who)
        for _ in range(2):
            d.act('叫醒', 乘客='陆照', **who)
            d.act('过标', **who)
        assert d.read('值夜', **who)[0]['交杯'] == '陆照'
        d.act('叫醒', 乘客='严苗', reject=True, **who)
        d.act('过标', **who)
        third = d.read('点名簿', **who)[2]
        assert (third['原定'], third['交杯'], third['响处']) == ('严苗', '陆照', '七下')
        d.act('过标', **who)
        d.act('设夹', 铺=铺, 接线=接线, **who)
        d.act('换铺', 甲='六上', 乙='七上', reject=True, **who)
        d.act('过标', **who)
        state, = d.read('值夜', **who)
        assert state['结果'] and state['永失'] == 永失
        d.act('验杯', 单号='late', reject=True, **who)
