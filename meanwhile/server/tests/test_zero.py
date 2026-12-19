"""零号观测室：暗片与双印、跨轨限位、定轨后果。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def test_zero_delayed_exposure_and_same_tick_proof():
    with ephemeral_server() as server:
        d = Desk(server, 'zero', 'investigator')
        assert all(not d.read(v, 调查员=R) for v in ('监视器', '物证台', '事故卷'))
        d.act('过拍', 调查员=R, reject=True)
        d.act('开局', author=True, 调查员=R, 姓名='黄映棠')
        check, = d.act('辨字', 调查员=R, 单号='vest')
        log, = d.read('rules.investigation.记录', 调查员=R)
        assert 1 <= log['点数'] == check['点数'] <= 100 and log['目标'] == 55
        assert ('快挡' in d.read('监视器', 调查员=R)[0]['背字']) == (log['点数'] <= 55)
        d.act('辨字', 调查员=R, 单号='again', reject=True)
        d.act('定轨', 调查员=R, 选择='甲', reject=True)
        d.act('洗片', 调查员=R, 操作='封甲', reject=True)
        d.act('洗片', 调查员=R, 操作='封乙')
        d.act('洗片', 调查员=R, 操作='显影', reject=True)
        d.act('压尺', 调查员=R, 手法='拓印')
        d.act('切镜', 调查员=R, 接入='乙')
        d.act('压尺', 调查员=R, 手法='拓印')
        d.act('切镜', 调查员=R, 接入='黑屏')
        d.act('压尺', 调查员=R, 手法='下销', reject=True)
        for _ in range(3):
            d.act('过拍', 调查员=R)
        assert d.read('物证台', 调查员=R)[0]['标高'] == -1
        d.act('洗片', 调查员=R, 操作='封甲', reject=True)
        d.act('洗片', 调查员=R, 操作='显影')
        p, = d.read('物证台', 调查员=R)
        assert p['甲拍'] == p['乙拍'] == p['摄于'] == 0 and p['照片'] == '乙'
        assert (p['甲印'], p['乙印'], p['标高']) == (2, 10, 10)
        d.act('切镜', 调查员=R, 接入='乙')
        assert d.read('监视器', 调查员=R)[0]['直播高度'] == 7
        d.act('切镜', 调查员=R, 接入='甲')
        d.act('过拍', 调查员=R)
        d.act('定轨', 调查员=R, 选择='兼容')
        end, = d.read('事故卷', 调查员=R)
        assert end['甲终高'] == end['乙终高'] == 6 and '两人' in end['井口'] and '停用' in end['旁证']
        d.act('过拍', 调查员=R, reject=True)
        d.act('切镜', 调查员=R, 接入='乙', reject=True)
        d.act('定轨', 调查员=R, 选择='乙', reject=True)
        assert d.read('监视器', 调查员=R)[0]['余电'] == 2


@pytest.mark.parametrize('method,choice,height,result', [
    ('下销', '兼容', 6, '两人'), ('拓印', '兼容', 12, '错层'),
    ('拓印', '甲', 12, '顶缓冲'), ('拓印', '乙', 12, '平层'),
])
def test_zero_pin_catches_fast_car_across_tracks(method, choice, height, result):
    with ephemeral_server() as server:
        d = Desk(server, 'zero', 'investigator')
        d.act('开局', author=True, 调查员=R, 姓名='黄映棠')
        for tick in range(1, 9):
            if tick in (2, 4, 5):
                d.act('切镜', 调查员=R, 接入={2: '黑屏', 4: '甲', 5: '乙'}[tick])
            if tick == 5:
                d.act('压尺', 调查员=R, 手法=method)
                d.act('切镜', 调查员=R, 接入='黑屏')
            d.act('过拍', 调查员=R)
        d.act('过拍', 调查员=R, reject=True)
        d.act('切镜', 调查员=R, 接入='乙', reject=True)
        d.act('定轨', 调查员=R, 选择=choice)
        end, = d.read('事故卷', 调查员=R)
        assert (end['甲终高'], end['乙终高']) == (height, 6)
        assert result in end['井口'] and '失误' in end['旁证']
