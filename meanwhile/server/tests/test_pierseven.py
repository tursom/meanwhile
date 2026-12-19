"""第七码头：实发、雾窗显字和船主决策是三个不同的时点。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_pierseven_relay_and_split_delivery():
    with ephemeral_server() as server:
        d = Desk(server, 'pierseven', 'investigator')
        p = dict(调查员=ref('investigator'))
        for view in ('灯房', '航图', '对时卷'):
            assert not d.read(view, **p)
        d.act('过一分钟', reject=True, **p)
        d.act('开局', author=True, 姓名='陶沅秋', **p)
        result, = d.act('斜看底纸', 单号='paper', **p)
        row, = d.read('rules.investigation.记录', **p)
        assert 1 <= row['点数'] == result['点数'] <= 100 and row['目标'] == 55
        assert row['成功'] == ('负三分' in d.read('灯房', **p)[0]['底纸']) == (row['点数'] <= 55)
        d.act('斜看底纸', 单号='again', reject=True, **p)
        for _ in range(2):
            d.act('发灯', 朝向='东', 灯号='长短', **p)
            d.act('扣廊', 朝向='东', reject=True, **p)
            assert d.read('航图', **p)[0]['东距'] == 4
            d.act('过一分钟', **p)
        d.act('扣廊', 朝向='西', **p)
        d.act('过一分钟', **p)
        d.act('扣廊', 朝向='东', reject=True, **p)
        d.act('绞网', **p)
        d.act('过一分钟', **p)
        d.act('发灯', 朝向='西', 灯号='长短', **p)
        d.act('过一分钟', **p)
        d.act('发灯', 朝向='西', 灯号='短长', reject=True, **p)
        assert d.read('灯房', **p)[0]['电匣'] == 0
        for _ in range(2):
            d.act('过一分钟', **p)
        log = d.read('对时卷', **p)
        assert [(r['西显'], r['西距']) for r in log] == [
            ('', 4), ('长短', 3), ('短长', 3), ('短长', 3), ('长短', 2), ('', 1), ('', 0)]
        assert [r['东距'] for r in log] == [4, 3, 2, 1, 0, 0, 0]
        assert log[-1]['东显'] == '短长'
        end, = d.read('航图', **p)
        assert end['收场'] and '进隔离廊' in end['双箸'] and '一箱' in end['青瓷']
        d.act('过一分钟', reject=True, **p)


def test_pierseven_overlap_probe_and_last_minute():
    with ephemeral_server() as server:
        d = Desk(server, 'pierseven', 'investigator')
        p = dict(调查员=ref('investigator'))
        d.act('开局', author=True, 姓名='陶沅秋', **p)
        d.act('发灯', 朝向='西', 灯号='短短长', **p)
        d.act('过一分钟', **p)
        d.act('发灯', 朝向='西', 灯号='短长', **p)
        d.act('过一分钟', **p)
        d.act('压印', **p)
        assert '负一分' in d.read('灯房', **p)[0]['底纸']
        d.act('过一分钟', **p)
        d.act('扣廊', 朝向='东', **p)
        d.act('过一分钟', **p)
        log = d.read('对时卷', **p)
        assert log[0]['西显'] == '短短长' and log[2]['东显'] == '长短短'
        assert log[1]['西显'] == '重光' and log[1]['西进']
        assert log[3]['东票'] == 1 and log[3]['东距'] == 4
        d.act('发灯', 朝向='东', 灯号='长短', **p)
        for _ in range(4):
            d.act('过一分钟', **p)
        end, = d.read('航图', **p)
        assert end['收场'] and '越栏' in end['双箸'] and '两箱' in end['青瓷']
        assert d.read('灯房', **p)[0]['电匣'] == 2
        d.act('发灯', 朝向='东', 灯号='短长', reject=True, **p)
        d.act('过一分钟', reject=True, **p)
