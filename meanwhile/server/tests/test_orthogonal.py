"""Exercise the two optional GM desks against fresh v2 workspaces and real pack locks."""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_nightbus_individual_choices_and_instruments():
    with ephemeral_server() as server:
        d = Desk(server, 'nightbus', 'ward', 'passenger', 'other')
        a, b = ref('passenger'), ref('other')
        assert d.read('天窗读数', 乘客=a) == []
        d.act('建站', author=True, 醒来室=ref('ward'))
        for actor, name in [(a, '甲'), (b, '乙')]:
            d.act('醒来', author=True, 乘客=actor, 醒来室=ref('ward'), 姓名=name, 拿手事='修门', 约定='接人', 手势='敲两下')
        d.act('记一笔', 乘客=a, 纸号='paper1', 栏='身体', 类别='复验', 原文='没松手，勾了两次')
        assert not d.read('乘客视角', 乘客=a)[0]['自己的手']
        d.act('换词', 乘客=a, 对象='自己的手', 直述=True)
        a_view, = d.read('乘客视角', 乘客=a)
        assert a_view['自己的手'] and not a_view['脸'] and not a_view['弥安的手']
        assert not d.read('乘客视角', 乘客=b)[0]['自己的手'] and not d.read('值班纸', 乘客=b)
        assert d.read('值班纸', 乘客=a)[0]['地点'] == '醒来室'
        d.act('观测一轮', 乘客=a, 布置='暗天', reject=True)
        d.move(a, 'sliding', 'hall', reject=True)
        d.act('std.spatial.Open', door=ref('sliding', 'edge'))
        d.move(a, 'sliding', 'hall')
        d.move(a, 'greenhouse', 'nursery')
        for light, end in [('亮灯', 18), ('回光镜', 18), ('暗天', 24)]:
            receipt, = d.act('观测一轮', 乘客=a, 布置=light)
            assert receipt['终'] == end
        assert d.read('苗床', 乘客=a) == [dict(周期=3, 养分=24)] and d.read('苗床', 乘客=b) == []
        d.move(a, 'steps', 'skylight')
        assert d.read('天窗读数', 乘客=b) == []
        first, = d.read('天窗读数', 乘客=a)
        assert (first['紫'], first['绿'], first['红']) == (156, -1, -1)
        d.act('发光', 乘客=a, 灯号='blind', 距离=9, 缺口='自选')
        assert d.read('天窗读数', 乘客=a)[1]['缺口'] == ''
        d.act('等到', 乘客=a, 六分刻=174)
        old, new = d.read('天窗读数', 乘客=a)
        assert (old['绿'], old['红'], new['紫'], new['绿'], new['缺口']) == (174, -1, 174, -1, '自选')
        d.act('等到', 乘客=a, 六分刻=173, reject=True)
        d.act('等到', 乘客=a, 六分刻=228)
        old, new = d.read('天窗读数', 乘客=a)
        assert (old['红'], new['绿'], new['红']) == (228, 183, 210)
        d.move(a, 'overlook', 'platform')
        d.move(a, 'inspection', 'yard')
        d.act('发车', 乘客=a, 单号='car', 每程站钟=8, 路程=6, 封签='一角折起')
        assert d.read('验收单', 乘客=a)[0]['往返车钟'] == -1
        d.act('回站拆封', 乘客=b, 单=ref('car'), reject=True)
        d.act('回站拆封', 乘客=a, 单=ref('car'))
        slip, = d.read('验收单', 乘客=a)
        assert (slip['往返站钟'], slip['往返车钟']) == (16, 20)
        d.move(a, 'inspection', 'platform')
        d.act('登记', 乘客=a, 今晚='留站', 明晚找谁='司机')
        assert d.read('乘客存根', 乘客=a) == [dict(今晚='留站', 明晚找谁='司机')]
        assert not d.read('乘客存根', 乘客=b)


def test_signature_ribbons_and_conditional_order():
    with ephemeral_server() as server:
        d = Desk(server, 'signature', 'council')
        file = ref('council')
        d.act('开席', author=True, 卷=file)
        assert len(d.read('收讯', 卷=file, 含旧带=False)) == 2
        assert [r['年'] for r in d.read('收讯', 卷=file, 含旧带=True)] == [9, 10, 11, 13, 13]
        d.act('封存', 卷=file, 原文='猜错了也保留')
        d.act('封存', 卷=file, 原文='改答案', reject=True)
        assert not d.read('拆信', 卷=file)
        for place, age in [('近圃', 11), ('远圃', 15)]:
            assert d.read('试印', 地点=place, 按印年=7) == [dict(航钟年=age, 有权=True)]
        assert not d.read('试印', 地点='近圃', 按印年=8)[0]['有权']
        for route, seats, time, ship in [('接回', 24, 37, 27), ('直送', 0, 37, 27), ('接人送镜', 24, 38, 28)]:
            plan, = d.read('航线试算', 路线=route, 接走=seats, 延误半年=0, 近圃加等半年=0)
            assert (plan['完工港历半年'], plan['船上半年']) == (time, ship)
        assert plan['远圃安置余位'] == 0 and plan['远圃'] == '可无缝交替'
        late, = d.read('航线试算', 路线='接人送镜', 接走=23, 延误半年=1, 近圃加等半年=0)
        wait, = d.read('航线试算', 路线='接人送镜', 接走=23, 延误半年=0, 近圃加等半年=1)
        assert late['远圃'] == wait['远圃'] == '错过交替'
        assert (late['船寿余半年'], wait['船寿余半年']) == (0, -1)
        assert not d.read('航线试算', 路线='直送', 接走=1, 延误半年=0, 近圃加等半年=0)
        d.act('签发', 卷=file, 首站='近圃', 带镜=True, 延误半年=0, 遇拒时='留下客粮', 裁定='两印有效')
        assert not d.read('船上记录', 卷=file)
        log = dict(卷=file, 路线='接人送镜', 接走=23, 当事人的话='我留下')
        d.act('写日志', **log, 近圃加等半年=1, 留粮人半年=13, reject=True)
        d.act('写日志', **log, 近圃加等半年=0, 留粮人半年=14, reject=True)
        d.act('写日志', **log, 近圃加等半年=0, 留粮人半年=13)
        assert d.read('船上记录', 卷=file)[0]['接走'] == 23
        assert d.read('随船副本', 卷=file)[0]['遇拒时'] == '留下客粮'
        d.act('翻到封底', 卷=file)
        assert d.read('收讯', 卷=file, 含旧带=False) == [dict(年=19, 色='红', 令='驻', 齿纹=86)]
        assert d.read('拆信', 卷=file) == [dict(当年原文='猜错了也保留')]
