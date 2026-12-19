"""极光收报人：同样的抢频顺序，接力改变第二站及井口的发报窗口。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


@pytest.mark.parametrize('relay', [True, False])
def test_aurora_four_watches(relay):
    with ephemeral_server() as server:
        d = Desk(server, 'aurora', 'investigator')
        r = ref('investigator')

        def act(op, **kw):
            return d.act(op, investigator=r, **kw)

        def send(to, reverse=False, reject=False):
            act('SendWarning', recipient=to, use_reverse_key=reverse, reject=reject)

        def panel():
            return d.read('ReceivingDesk', investigator=r)[0]

        def listen(n):
            assert panel()['chapter'] == n and not panel()['returning_echo']
            check, = act('VerifyEcho', check_id=f'watch{n}')
            assert check['target'] == 55 and 1 <= check['roll'] <= 100
            assert panel()['returning_echo'] and panel()['has_ground_wire'] == check['success'] == (check['roll'] <= 55)
            act('VerifyEcho', check_id='again', reject=True)
            return check['success']

        for view in ('ReceivingDesk', 'AcknowledgmentLog', 'rules.investigation.Profile', 'rules.investigation.CheckHistory'):
            assert not d.read(view, investigator=r)
        act('VerifyEcho', check_id='early', reject=True)
        act('Start', author=True, name='何枕川')
        send('甲', reject=True)
        listen(1)
        send('甲')
        send('乙' if relay else '丙')
        assert panel()['distortion'] == (2 if relay else 0)
        act('HandOverShift', reject=True)
        send('丙', reject=True)
        act('ListenSilently')
        act('SendFinalReport', decision='烧断', reject=True)
        act('HandOverShift')

        grounded = listen(2)
        assert panel()['second_beat'] == ('乙' if relay else '甲')
        send('甲')
        send('乙')
        assert panel()['distortion'] == (0 if relay else 2)
        if relay:
            send('丙')
        else:
            send('丙', reject=True)
            act('ListenSilently')
        act('HandOverShift')
        assert panel()['distortion'] == int(relay and not grounded)

        listen(3)
        assert panel()['first_beat'] == ('甲' if relay else '乙')
        send('甲')
        send('乙' if relay else '丙')
        send('乙', reject=True)  # 重复或超时
        act('ListenSilently')
        act('HandOverShift')

        grounded = listen(4)
        assert panel()['reverse_key_allowed'] == relay
        act('SendFinalReport', decision='留线', reject=True)
        send('甲', reverse=True, reject=True)
        send('甲')
        send('乙')
        send('丙', reject=True)
        send('丙', reverse=True, reject=not relay)
        if not relay:
            act('ListenSilently')
        act('HandOverShift', reject=True)
        act('SendFinalReport', decision='留线' if relay else '烧断')
        log, = d.read('AcknowledgmentLog', investigator=r)
        assert [log[k] for k in ('ridge_station', 'cable_station', 'wax_cylinder_hall', 'wellhead')] == (
            ['甲乙', '甲乙丙', '甲乙', '甲乙丙'] if relay else ['甲丙', '甲乙', '甲丙', '甲乙'])
        ending = ('两份署名' if grounded else '平安报') if relay else '烧断'
        assert ending in log['outcome']
        act('SendFinalReport', decision='烧断', reject=True)
        act('ListenSilently', reject=True)
        assert len(d.read('rules.investigation.CheckHistory', investigator=r)) == 4
