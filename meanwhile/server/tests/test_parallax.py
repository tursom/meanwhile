"""双盲星图：封存、换席、同读与不可逆的末次采样。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_parallax_blind_crossover():
    with ephemeral_server() as server:
        d = Desk(server, 'parallax', 'investigator')
        r = ref('investigator')
        assert not d.read('盲表', 调查员=r) and not d.read('值夜簿', 调查员=r)
        d.act('追帧', 调查员=r, 单号='trace', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='季闻溪')
        d.act('联测', 调查员=r, 排席='双苓', reject=True)
        receipt, = d.act('追帧', 调查员=r, 单号='trace')
        row, = d.read('rules.investigation.记录', 调查员=r)
        assert row['目标'] == 55 and 1 <= row['点数'] == receipt['点数'] <= 100
        assert row['成功'] == (row['点数'] <= 55) == ('早四毫秒' in d.read('值夜簿', 调查员=r)[0]['旧报'])
        d.act('追帧', 调查员=r, 单号='another', reject=True)
        d.act('封存', 调查员=r, 正排='东早', 倒排='东晚', 同读='齐平')
        d.act('联测', 调查员=r, 排席='贺苓')
        d.act('封存', 调查员=r, 正排='齐平', 倒排='齐平', 同读='齐平', reject=True)
        d.act('联测', 调查员=r, 排席='贺苓', reject=True)
        d.act('联测', 调查员=r, 排席='苓贺')
        d.act('揭盲', 调查员=r, reject=True)
        d.act('联测', 调查员=r, 排席='双苓')
        for entry in d.read('盲表', 调查员=r):
            assert entry['东毫秒'] is entry['西毫秒'] is entry['实测'] is None
        d.act('守主星', 调查员=r, 首读='沈苓', 移窗毫秒=-4, reject=True)
        d.act('揭盲', 调查员=r)
        table = d.read('盲表', 调查员=r)
        assert [(x['东毫秒'], x['西毫秒']) for x in table] == [(4, -4), (-4, 4), (-4, -4)]
        assert all(x['预报'] == x['实测'] for x in table)
        d.act('联测', 调查员=r, 排席='双贺', reject=True)
        d.act('守主星', 调查员=r, 首读='沈苓', 移窗毫秒=-4)
        log, = d.read('值夜簿', 调查员=r)
        assert '全中' in log['研究结论'] and '都录到' in log['终报']
        d.act('守主星', 调查员=r, 首读='撤镜', 移窗毫秒=0, reject=True)


def test_parallax_fourth_star_salvages_bad_prediction():
    with ephemeral_server() as server:
        d = Desk(server, 'parallax', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='季闻溪')
        d.act('封存', 调查员=r, 正排='齐平', 倒排='齐平', 同读='齐平')
        for pair in ['双苓', '双贺', '贺苓', '苓贺']:
            d.act('联测', 调查员=r, 排席=pair)
        d.act('揭盲', 调查员=r)
        assert d.read('盲表', 调查员=r)[1]['西毫秒'] == 4
        d.act('守主星', 调查员=r, 首读='撤镜', 移窗毫秒=4, reject=True)
        d.act('守主星', 调查员=r, 首读='贺鸣', 移窗毫秒=-4)
        log, = d.read('值夜簿', 调查员=r)
        assert '试用' in log['研究结论'] and '错过' in log['终报']
