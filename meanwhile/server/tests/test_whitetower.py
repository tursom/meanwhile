"""白塔疗养院：同一台印机，遮名与阻断空框是同一个动作。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_whitetower_private_handoff():
    with ephemeral_server() as server:
        d = Desk(server, 'whitetower', 'investigator')
        r = ref('investigator')
        assert not d.read('三翼', 调查员=r) and not d.read('钟房', 调查员=r)
        d.act('报时', 调查员=r, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='乔闻溪')
        assert sum(x['人数'] for x in d.read('三翼', 调查员=r)) + 1 == 36
        d.act('交谈', 调查员=r, 楼='东', 问='出示走纸证据', reject=True)
        check, = d.act('辨压痕', 调查员=r, 单号='wax')
        assert check['成功'] == (check['点数'] <= check['目标'] == 55)
        assert d.read('钟房', 调查员=r)[0]['工位'] == (2 if check['成功'] else 1)
        d.act('辨压痕', 调查员=r, 单号='again', reject=True)
        slip, = d.act('排字', 调查员=r, 楼='西', 字='空框', 试送=True)
        assert (slip['线路'], slip['无套时']) == ('西出东收', '自行判断')
        d.act('交谈', 调查员=r, 楼='东', 问='出示走纸证据')
        d.act('报时', 调查员=r)
        east, _, west = d.read('三翼', 调查员=r)
        assert east['折名'] and east['自认'] == west['题头'] == '医生'
        for wing in ('西', '东'):
            d.act('排字', 调查员=r, 楼=wing, 字='空框', 试送=False)
        d.act('移套', 调查员=r, 位置='东', reject=True)
        d.act('报时', 调查员=r)
        east, south, west = d.read('三翼', 调查员=r)
        assert east['本职'] == '病人' and east['自认'] == '自行判断' and not east['外泄']
        assert east['上次回答'] == '能把名字也挡住吗？'
        assert south['题头'] == '空框' and west['自认'] == '医生'
        for wing in ('南', '西'):
            d.act('移套', 调查员=r, 位置=wing)
            d.act('报时', 调查员=r)
        assert not any(x['外泄'] for x in d.read('三翼', 调查员=r))
        d.act('交班', 调查员=r, 处理='递交匿名样张')
        clock, = d.read('钟房', 调查员=r)
        assert not clock['未解人数'] and not clock['外泄人数'] and '监察' in clock['结案']
        assert '挥挥手' in clock['晨景']
        d.act('交班', 调查员=r, 处理='封存', reject=True)
        d.act('交谈', 调查员=r, 楼='东', 问='称谓', reject=True)


def test_whitetower_cover_holds_belief_and_signature_returns():
    with ephemeral_server() as server:
        d = Desk(server, 'whitetower', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='乔闻溪')
        d.act('交班', 调查员=r, 处理='封存', reject=True)
        d.act('排字', 调查员=r, 楼='西', 字='空框', 试送=False)
        d.act('排字', 调查员=r, 楼='东', 字='护士', 试送=False)
        d.act('报时', 调查员=r)
        answer, = d.act('交谈', 调查员=r, 楼='东', 问='称谓')
        assert answer['回答'] == '叫我谷青吧。'
        d.act('报时', 调查员=r)
        d.act('移套', 调查员=r, 位置='西')
        d.act('报时', 调查员=r)
        assert d.read('三翼', 调查员=r)[2]['题头'] == '医生'
        d.act('报时', 调查员=r)
        east, south, west = d.read('三翼', 调查员=r)
        assert [east['外泄'], south['外泄'], west['外泄']] == [11, 12, 0]
        assert east['自认'] == '医生' and east['上次回答'] == answer['回答']
        assert south['自认'] == '护士' and south['强印次数'] == 4
        assert west['强印次数'] == 2 and d.read('钟房', 调查员=r)[0]['未解人数'] == 35
        d.act('报时', 调查员=r, reject=True)
        d.act('交班', 调查员=r, 处理='递交匿名样张', reject=True)
        d.act('交班', 调查员=r, 处理='封存')
        clock, = d.read('钟房', 调查员=r)
        assert '封存' in clock['结案'] and clock['外泄人数'] == 23 and '照抄' in clock['晨景']
