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
            return d.act(op, 调查员=r, **kw)

        def send(to, reverse=False, reject=False):
            act('预警', 对象=to, 反键=reverse, reject=reject)

        def panel():
            return d.read('收报台', 调查员=r)[0]

        def listen(n):
            assert panel()['章'] == n and not panel()['归声']
            check, = act('核听', 单号=f'watch{n}')
            assert check['目标'] == 55 and 1 <= check['点数'] <= 100
            assert panel()['归声'] and panel()['地线'] == check['成功'] == (check['点数'] <= 55)
            act('核听', 单号='again', reject=True)
            return check['成功']

        for view in ('收报台', '回执簿', 'rules.investigation.人物', 'rules.investigation.记录'):
            assert not d.read(view, 调查员=r)
        act('核听', 单号='early', reject=True)
        act('开局', author=True, 姓名='何枕川')
        send('甲', reject=True)
        listen(1)
        send('甲')
        send('乙' if relay else '丙')
        assert panel()['失真'] == (2 if relay else 0)
        act('交班', reject=True)
        send('丙', reject=True)
        act('静听')
        act('终报', 处置='烧断', reject=True)
        act('交班')

        grounded = listen(2)
        assert panel()['二拍'] == ('乙' if relay else '甲')
        send('甲')
        send('乙')
        assert panel()['失真'] == (0 if relay else 2)
        if relay:
            send('丙')
        else:
            send('丙', reject=True)
            act('静听')
        act('交班')
        assert panel()['失真'] == int(relay and not grounded)

        listen(3)
        assert panel()['一拍'] == ('甲' if relay else '乙')
        send('甲')
        send('乙' if relay else '丙')
        send('乙', reject=True)  # 重复或超时
        act('静听')
        act('交班')

        grounded = listen(4)
        assert panel()['反键许可'] == relay
        act('终报', 处置='留线', reject=True)
        send('甲', reverse=True, reject=True)
        send('甲')
        send('乙')
        send('丙', reject=True)
        send('丙', reverse=True, reject=not relay)
        if not relay:
            act('静听')
        act('交班', reject=True)
        act('终报', 处置='留线' if relay else '烧断')
        log, = d.read('回执簿', 调查员=r)
        assert [log[k] for k in ('岗台', '吊站', '筒馆', '井口')] == (
            ['甲乙', '甲乙丙', '甲乙', '甲乙丙'] if relay else ['甲丙', '甲乙', '甲丙', '甲乙'])
        ending = ('两份署名' if grounded else '平安报') if relay else '烧断'
        assert ending in log['结局']
        act('终报', 处置='烧断', reject=True)
        act('静听', reject=True)
        assert len(d.read('rules.investigation.记录', 调查员=r)) == 4
