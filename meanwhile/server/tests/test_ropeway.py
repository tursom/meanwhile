"""多出来的绳结：换伴、倒序和重排留下不同的记忆账。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def arrange(d, order, listener, reject=False):
    d.act('TryFormation', investigator=R, leader=order[0], middle=order[1], last_climber=order[2], listener=listener, reject=reject)


def test_ropeway_pairing_and_return():
    with ephemeral_server() as server:
        d = Desk(server, 'ropeway', 'investigator')
        for view in ('RopeStation', 'WaxPaper', 'AtMountainFoot'):
            assert not d.read(view, investigator=R)
        arrange(d, '红蓝黄', '蓝', reject=True)
        d.act('Start', author=True, investigator=R, name='贺遥川')
        check, = d.act('ReadRopeMarker', investigator=R, check_id='label1')
        assert check['target'] == 55 and check['success'] == (check['roll'] <= 55)
        assert ('第二格白' in d.read('RopeStation', investigator=R)[0]['rope_marker']) == check['success']
        d.act('ReadRopeMarker', investigator=R, check_id='label2', reject=True)
        arrange(d, '红红黄', '黄', reject=True)
        arrange(d, '红蓝黄', '黄')
        d.act('AnswerTheName', investigator=R, reject=True)
        arrange(d, '红蓝黄', '蓝')
        d.act('AnswerTheName', investigator=R, reject=True)
        arrange(d, '黄蓝红', '蓝')
        arrange(d, '红蓝黄', '红')
        arrange(d, '红蓝黄', '黄')
        log = d.read('WaxPaper', investigator=R)
        assert [(p['knot_count'], p['white_knot_positions'], p['remembers_four'], p['remembers_only_three']) for p in log] == [
            (4, '二', '红', '蓝'), (5, '二、四', '红', '黄'), (5, '二、四', '黄', '红'),
            (4, '三', '蓝', '黄'), (4, '二', '红', '蓝')]
        assert len({p['erased_memory'] for p in log}) == 5
        arrange(d, '红黄蓝', '蓝', reject=True)
        d.act('AnswerTheName', investigator=R)
        end, = d.read('AtMountainFoot', investigator=R)
        assert end['outcome'] == '四人下山' and '见你' in end['aftermath']
        d.act('AnswerTheName', investigator=R, reject=True)
        d.act('WithdrawTeam', investigator=R, reject=True)


def test_ropeway_leave_with_a_name():
    with ephemeral_server() as server:
        d = Desk(server, 'ropeway', 'investigator')
        d.act('Start', author=True, investigator=R, name='贺遥川')
        d.act('WithdrawTeam', investigator=R, reject=True)
        arrange(d, '黄红蓝', '红')
        d.act('WithdrawTeam', investigator=R)
        assert '崔翎' in d.read('AtMountainFoot', investigator=R)[0]['aftermath']
        arrange(d, '红黄蓝', '蓝', reject=True)
        d.act('ReadRopeMarker', investigator=R, check_id='late', reject=True)
        assert d.read('RopeStation', investigator=R)[0]['attempts_left'] == 4
