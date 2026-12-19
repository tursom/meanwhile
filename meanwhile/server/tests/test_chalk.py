"""消去第九行：杯数、柜口偏移与交接。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_chalk_recover_both_tracks_and_consent():
    with ephemeral_server() as server:
        d = Desk(server, 'chalk', 'investigator')
        r = ref('investigator')
        assert not d.read('粉笔表', 调查员=r) and not d.read('展厅', 调查员=r)
        d.act('擦行', 调查员=r, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='祁照青')
        check, = d.act('辨压痕', 调查员=r, 单号='impression')
        record, = d.read('rules.investigation.记录', 调查员=r)
        assert 1 <= check['点数'] == record['点数'] <= 100 and record['目标'] == 55
        assert record['成功'] == check['成功'] == (record['点数'] <= 55)
        board, = d.read('粉笔表', 调查员=r)
        assert board['余纸'] == (4 if check['成功'] else 3) and '四口见三格' in board['压痕']
        d.act('辨压痕', 调查员=r, 单号='again', reject=True)
        d.act('分杯', 调查员=r, 讲台杯=5)
        board, = d.read('粉笔表', 调查员=r)
        assert (board['窗台杯'], board['增减'], board['柜内格号']) == (1, 2, 4)
        d.act('擦行', 调查员=r)
        assert d.read('粉笔表', 调查员=r)[0]['柜内格号'] == 2
        d.act('分杯', 调查员=r, 讲台杯=0, reject=True)
        d.act('复写', 调查员=r, 取件=True)
        d.act('分杯', 调查员=r, 讲台杯=3)
        d.act('交接', 调查员=r, 方案='只展报站声', reject=True)
        d.act('分杯', 调查员=r, 讲台杯=0)
        d.act('擦行', 调查员=r)
        assert d.read('粉笔表', 调查员=r)[0]['柜内格号'] == 7
        d.act('复写', 调查员=r, 取件=True)
        d.act('交接', 调查员=r, 方案='只展报站声', reject=True)
        d.act('分杯', 调查员=r, 讲台杯=3)
        d.act('交接', 调查员=r, 方案='只展报站声')
        assert '点名册那一轨封存' in d.read('展厅', 调查员=r)[0]['回执']
        d.act('擦行', 调查员=r, reject=True)
        d.act('交接', 调查员=r, 方案='撤下展项', reject=True)


def test_chalk_repeated_offset_and_last_sheet():
    with ephemeral_server() as server:
        d = Desk(server, 'chalk', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='祁照青')
        d.act('交接', 调查员=r, 方案='原状送审', reject=True)
        d.act('分杯', 调查员=r, 讲台杯=7, reject=True)
        for n, (cups, slot) in enumerate([(6, 1), (3, 4), (6, 1), (0, 7)], 1):
            d.act('分杯', 调查员=r, 讲台杯=cups)
            d.act('擦行', 调查员=r)
            board, = d.read('粉笔表', 调查员=r)
            assert (board['柜内格号'], board['余纸'], board['第九行']) == (slot, 4 - n, '已擦')
            d.act('擦行', 调查员=r, reject=True)
            if slot != 7:
                d.act('复写', 调查员=r, 取件=True, reject=True)
            d.act('复写', 调查员=r, 取件=slot == 7)
        d.act('分杯', 调查员=r, 讲台杯=3)
        d.act('擦行', 调查员=r, reject=True)
        d.act('交接', 调查员=r, 方案='只展报站声', reject=True)
        d.act('交接', 调查员=r, 方案='撤下展项')
        assert '撤展回条' in d.read('展厅', 调查员=r)[0]['回执']
