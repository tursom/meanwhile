"""梨园休养所：口述跟砧走，落款与记忆分别结算。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_orchard_two_voices_one_source():
    with ephemeral_server() as server:
        d = Desk(server, 'orchard', 'investigator')
        r = ref('investigator')
        for view in ('接枝台', '问讯', '交班', 'rules.investigation.人物', 'rules.investigation.记录'):
            assert d.read(view, 调查员=r) == []
        d.act('验底册', 调查员=r, 单号='ledger', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='秦泊秋')
        d.act('接问', 调查员=r, 受问人='阮苇', 接到='北砧', reject=True)
        check, = d.act('验底册', 调查员=r, 单号='ledger')
        d.act('验底册', 调查员=r, 单号='again', reject=True)
        row, = d.read('rules.investigation.记录', 调查员=r)
        assert row['目标'] == 55 and 1 <= row['点数'] == check['点数'] <= 100
        assert row['成功'] == check['成功'] == (check['点数'] <= 55)
        desk, = d.read('接枝台', 调查员=r)
        assert '阮菱领燕票' in desk['底册'] and desk['湿布'] == (4 if row['成功'] else 3)
        for name in ('阮苇', '阮菱'):
            d.act('接问', 调查员=r, 受问人=name, 接到='南砧')
        d.act('具名', 调查员=r, 床边人='阮菱', reject=True)
        north, = d.act('接问', 调查员=r, 受问人='阮苇', 接到='北砧')
        a, b, c = d.read('问讯', 调查员=r)
        assert a['口述'] == b['口述'] != c['口述'] and c == north
        assert d.read('接枝台', 调查员=r)[0]['湿布'] == desk['湿布'] - 3
        d.act('具名', 调查员=r, 床边人='阮菱')
        end, = d.read('交班', 调查员=r)
        assert '交给阮菱' in end['船班'] and '各自' in end['姐妹']
        d.act('存疑', 调查员=r, reject=True)
        d.act('接问', 调查员=r, 受问人='阮菱', 接到='北砧', reject=True)


def test_orchard_exhausted_single_source_can_still_close():
    with ephemeral_server() as server:
        d = Desk(server, 'orchard', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='秦泊秋')
        d.act('验底册', 调查员=r, 单号='roots')
        d.act('存疑', 调查员=r, reject=True)
        for i in range(d.read('接枝台', 调查员=r)[0]['湿布']):
            d.act('接问', 调查员=r, 受问人=('阮苇', '阮菱')[i % 2], 接到='北砧')
        d.act('接问', 调查员=r, 受问人='阮苇', 接到='南砧', reject=True)
        d.act('存疑', 调查员=r)
        end, = d.read('交班', 调查员=r)
        assert '另招' in end['船班'] and '谁也想不起' in end['姐妹']
        d.act('存疑', 调查员=r, reject=True)
