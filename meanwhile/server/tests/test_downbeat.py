"""无声的返场：差分监听、私下联签与播出许可。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_downbeat_cut_at_double_click():
    with ephemeral_server() as server:
        d = Desk(server, 'downbeat', 'investigator')
        r = ref('investigator')
        for view in ('倒计时', '分轨表', '幕启'):
            assert not d.read(view, 调查员=r)
        d.act('单谈', 调查员=r, 找谁='键盘', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='何沐弦')
        check, = d.act('查跳线', 调查员=r, 单号='gain01')
        row, = d.read('rules.investigation.记录', 调查员=r)
        assert row['目标'] == 55 and row['扣理智'] == 0
        assert row['成功'] == check['成功'] == (row['点数'] <= 55)
        assert ('+2' in d.read('倒计时', 调查员=r)[0]['贴条']) == row['成功']
        d.act('查跳线', 调查员=r, 单号='gain02', reject=True)
        d.act('单谈', 调查员=r, 找谁='键盘')
        d.act('交台', 调查员=r, 对讲轨='封存', reject=True)
        d.act('试混', 调查员=r, 唱='正送', 键='正送', 鼓='正送')
        d.act('交台', 调查员=r, 对讲轨='整轨公开', reject=True)
        d.act('试混', 调查员=r, 唱='静音', 键='正送', 鼓='反相')
        d.act('核剪', 调查员=r, reject=True)
        d.act('试混', 调查员=r, 唱='正送', 键='反相', 鼓='静音')
        mixes = d.read('分轨表', 调查员=r)
        assert [(m['灯'], m['话']) for m in mixes] == [(0, 0), (0, 3), (3, 0)]
        assert '退学' in mixes[1]['耳机'] and '双击' in mixes[2]['耳机']
        d.act('交台', 调查员=r, 对讲轨='剪段公开', reject=True)
        d.act('核剪', 调查员=r)
        d.act('交台', 调查员=r, 对讲轨='剪段公开')
        assert '合作展演' in d.read('幕启', 调查员=r)[0]['台前']
        d.act('单谈', 调查员=r, 找谁='主唱', reject=True)
        d.act('交台', 调查员=r, 对讲轨='整轨公开', reject=True)
        assert d.read('倒计时', 调查员=r)[0]['余格'] == 1


def test_downbeat_last_slot_preserves_a_conversation_and_sealing():
    with ephemeral_server() as server:
        d = Desk(server, 'downbeat', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='何沐弦')
        d.act('试混', 调查员=r, 唱='静音', 键='静音', 鼓='静音', reject=True)
        for _ in range(6):
            d.act('试混', 调查员=r, 唱='静音', 键='反相', 鼓='正送')
        assert [m['话'] for m in d.read('分轨表', 调查员=r)] == [-3] * 6
        d.act('试混', 调查员=r, 唱='正送', 键='反相', 鼓='静音', reject=True)
        d.act('交台', 调查员=r, 对讲轨='封存', reject=True)
        d.act('单谈', 调查员=r, 找谁='主唱')
        d.act('单谈', 调查员=r, 找谁='键盘', reject=True)
        d.act('交台', 调查员=r, 对讲轨='封存')
        assert '复议' in d.read('幕启', 调查员=r)[0]['台后']
