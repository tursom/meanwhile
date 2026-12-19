"""合租条款：复写纸只留末稿，提案不等于承诺。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_lease_shared_radio():
    with ephemeral_server() as server:
        d = Desk(server, 'lease', 'investigator')
        r = ref('investigator')
        for view in ('桌面', '试印簿', '翌晨', 'rules.investigation.人物', 'rules.investigation.记录'):
            assert d.read(view, 调查员=r) == []
        d.act('谈排班', 调查员=r, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='栗原千秋')
        d.act('试印', 调查员=r, 我方='留空', 律方='听夜赛', reject=True)
        d.act('谈排班', 调查员=r)
        d.act('续签', 调查员=r, 确认稿号=0, reject=True)
        check, = d.act('侧看垫板', 调查员=r, 单号='board')
        d.act('侧看垫板', 调查员=r, 单号='again', reject=True)
        record, = d.read('rules.investigation.记录', 调查员=r)
        assert record['目标'] == 55 and record['扣理智'] == 0
        assert 1 <= record['点数'] == check['点数'] <= 100
        assert record['成功'] == check['成功'] == (record['点数'] <= 55)
        desk, = d.read('桌面', 调查员=r)
        assert desk['复写纸'] == 3 + int(record['成功']) and desk['压痕']

        for shift in ('留空', '听夜赛', '捏饭团'):
            slip, = d.act('试印', 调查员=r, 我方=shift, 律方='听夜赛')
            assert d.read('试印簿', 调查员=r)[-1] == slip
        assert [(s['饭锅'], s['热水瓶'], s['收音机']) for s in d.read('试印簿', 调查员=r)] == [
            ('二〇三室', '律', '律'), ('二〇三室', '两人', '两人'), ('调查员', '律', '两人')]
        d.act('续签', 调查员=r, 确认稿号=2, reject=True)
        d.act('续签', 调查员=r, 确认稿号=3)
        end, = d.read('翌晨', 调查员=r)
        assert end['生效稿'] == 3 and '调频轮' in end['明早']
        d.act('不续租', 调查员=r, reject=True)
        d.act('试印', 调查员=r, 我方='装便当', 律方='装便当', reject=True)


def test_lease_can_walk_away_after_last_copy():
    with ephemeral_server() as server:
        d = Desk(server, 'lease', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='栗原千秋')
        d.act('谈排班', 调查员=r)
        for shift in ('装便当', '听夜赛', '装便当'):
            d.act('试印', 调查员=r, 我方=shift, 律方='装便当')
        d.act('试印', 调查员=r, 我方='留空', 律方='装便当', reject=True)
        first, other, last = d.read('试印簿', 调查员=r)
        assert first | {'稿号': 3} == last and last['收音机'] == '二〇三室'
        assert other['收音机'] == '调查员' and other['热水瓶'] == '两人'
        d.act('不续租', 调查员=r)
        d.act('续签', 调查员=r, 确认稿号=3, reject=True)
        d.act('侧看垫板', 调查员=r, 单号='late', reject=True)
        assert d.read('翌晨', 调查员=r)[0]['生效稿'] == 0
        assert d.read('桌面', 调查员=r)[0]['复写纸'] == 0
