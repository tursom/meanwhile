"""无门档案馆：同样的两份拓本，藏人或引荐决定谁肯作证。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


@pytest.mark.parametrize('inside', [False, True])
def test_archive_four_cities(inside):
    with ephemeral_server() as server:
        d = Desk(server, 'archive', 'investigator')
        r = ref('investigator')
        assert not d.read('阅览台', 调查员=r) and not d.read('押簿', 调查员=r)
        d.act('试印', 调查员=r, 章=1, 同名=True, 背贴背=True, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='蓝笙')
        d.act('交接', 调查员=r, 去向='藏人', reject=True)
        d.act('试印', 调查员=r, 章=4, 同名=True, 背贴背=False, reject=True)
        names = ['尹穗', '罗斐', '苏棉', '杜岑']
        ally, end = ('衬页社', '接席') if inside else ('互证会', '公证')
        corners = 0
        for n, name in enumerate(names, 1):
            desk, = d.read('阅览台', 调查员=r)
            assert (desk['章'], desk['卷主'], desk['显样'], desk['白样']) == (n, name, False, False)
            d.act('定案', 调查员=r, 处置='拆订', reject=True)
            method = '呈验' if n == 1 or (inside and n == 4) else '私拓'
            args = dict(调查员=r, 取样=method, 单号=f'sample{n}')
            for positive in (False, True):
                printout, = d.act('试印', 调查员=r, 章=n, 同名=n != 2, 背贴背=positive == (n != 4))
                assert printout['显'] == positive
                if not positive:
                    d.act('核验', **args, reject=True)
            check, = d.act('核验', **args)
            assert 1 <= check['点数'] <= 100 and check['目标'] == 55
            assert check['成功'] == (check['点数'] <= 55)
            corners += int(check['成功'])
            desk, = d.read('阅览台', 调查员=r)
            gap = 0 if inside else max(0, n - 2)
            assert desk['一景需角'] == gap and desk['裁角'] == corners
            d.act('调卷', 调查员=r, 卷主=names[n % 4], 交出='整段', reject=True)
            if corners < gap:
                d.act('调卷', 调查员=r, 卷主=name, 交出='一景', reject=True)
                d.act('调卷', 调查员=r, 卷主=name, 交出='整段')
            else:
                d.act('调卷', 调查员=r, 卷主=name, 交出='一景')
                corners -= gap
            desk, = d.read('阅览台', 调查员=r)
            assert desk['裁角'] == corners and ('越级' in desk['批注']) == (gap > 0)
            d.act('调卷', 调查员=r, 卷主=name, 交出='整段', reject=True)
            if n == 3:
                assert desk['拓本'] == 2
                d.act('交接', 调查员=r, 去向='互证会' if inside else '衬页社', reject=True)
            if n < 4:
                d.act('交接', 调查员=r, 去向=['引荐' if inside else '藏人', '遮名', ally][n - 1])
        d.act('定案', 调查员=r, 处置='公证' if inside else '接席', reject=True)
        d.act('定案', 调查员=r, 处置=end)
        ledger, = d.read('押簿', 调查员=r)
        assert ledger['同盟'] == ally and all(ledger[key] for key in names)
        assert ('归还' if inside else '赔付') in ledger['收场']
        d.act('定案', 调查员=r, 处置='拆订', reject=True)
        d.act('试印', 调查员=r, 章=4, 同名=True, 背贴背=False, reject=True)
        assert len(d.read('rules.investigation.记录', 调查员=r)) == 4
