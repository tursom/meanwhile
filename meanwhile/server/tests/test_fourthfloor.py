"""四楼不存在：同班异路、跨班复测、值夜与分梯接人。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def walk(d, side, how):
    d.act('走梯', 调查员=R, 梯=side, 做法=how, 门记='燕尾')
    return d.read('脚程', 调查员=R)[-1]


def test_fourthfloor_routes_and_watch():
    with ephemeral_server() as server:
        d = Desk(server, 'fourthfloor', 'investigator')
        for view in ('楼况', '脚程', '交班条'):
            assert not d.read(view, 调查员=R)
        d.act('留步', 调查员=R, 方式='睡觉', reject=True)
        d.act('开局', author=True, 调查员=R, 姓名='蔺岑')
        d.act('透光验单', 调查员=R, 单号='n15', reject=True)
        check, = d.act('透光验单', 调查员=R, 单号='fold')
        assert check['目标'] == 55 and (check['点数'] <= 55) == check['成功']
        assert d.read('楼况', 调查员=R)[0]['退住联'] == check['成功']
        d.act('透光验单', 调查员=R, 单号='twice', reject=True)
        d.act('布置', 调查员=R, 相机='西', 乔祯='自查', 施平='自查')
        assert walk(d, '西', '量梯')['台阶'] == 18
        d.act('留步', 调查员=R, 方式='睡觉')
        assert walk(d, '东', '标门')['门'] == '402'
        assert walk(d, '西', '量梯')['台阶'] == 18
        a, b, c, last = d.read('交班条', 调查员=R)
        assert a['画面'] == last['画面'] == '西晒门' and a['墙钟分'] == 0
        assert (b['乔位'], b['乔报']) == ('东', '402') and '姐姐回敲' in b['乔笺'] and '抵缴' in b['施报']
        assert c['机印'] == c['乔印'] == '燕尾' and c['镜头'] == '西' and '划走' in c['施报']
        assert d.read('脚程', 调查员=R)[2]['腕表分'] == c['墙钟分'] - 30
        d.act('布置', 调查员=R, 相机='西', 乔祯='东', 施平='西', reject=True)
        assert walk(d, '西', '穿门')['落脚'] == '天台'
        assert walk(d, '东', '穿门')['门'] == '砖墙'
        assert walk(d, '东', '穿门')['落脚'] == '三楼'
        d.act('走梯', 调查员=R, 梯='西', 做法='量梯', 门记='', reject=True)
        d.act('留步', 调查员=R, 方式='睡觉')
        d.act('布置', 调查员=R, 相机='收起', 乔祯='西', 施平='东')
        assert walk(d, '东', '穿门')['印'] == '燕尾'
        assert walk(d, '西', '搀扶')['落脚'] == '402'
        d.act('留步', 调查员=R, 方式='睡觉', reject=True)
        d.act('留步', 调查员=R, 方式='等候')
        assert '手铃' in walk(d, '东', '搀扶')['经过']
        d.act('退房', 调查员=R, 批注='核销')
        assert '两人签退' in d.read('楼况', 调查员=R)[0]['结果']
        d.act('退房', 调查员=R, 批注='续缴', reject=True)
        d.act('留步', 调查员=R, 方式='等候', reject=True)


@pytest.mark.parametrize('camera', [True, False])
def test_fourthfloor_last_flash_or_sealed_in(camera):
    with ephemeral_server() as server:
        d = Desk(server, 'fourthfloor', 'investigator')
        d.act('开局', author=True, 调查员=R, 姓名='蔺岑')
        walk(d, '西', '标门')
        assert walk(d, '西', '量梯')['台阶'] == 9
        d.act('布置', 调查员=R, 相机='西' if camera else '收起', 乔祯='自查', 施平='东')
        d.act('留步', 调查员=R, 方式='睡觉')
        d.act('退房', 调查员=R, 批注='公示', reject=True)
        assert walk(d, '西', '穿门')['落脚'] == '402'
        d.act('留步', 调查员=R, 方式='等候')
        attempt = walk(d, '东', '搀扶')
        if camera:
            assert '引闪' in attempt['经过'] and d.read('楼况', 调查员=R)[0]['余电'] == 0
            d.act('退房', 调查员=R, 批注='核销', reject=True)
            d.act('退房', 调查员=R, 批注='公示')
            assert '整楼清退' in d.read('楼况', 调查员=R)[0]['结果']
        else:
            assert attempt['落脚'] == '402'
            for _ in range(10):
                d.act('留步', 调查员=R, 方式='等候')
            end, = d.read('楼况', 调查员=R)
            assert end['时'] == 6 and '留在402' in end['结果'] and not end['押金已扣']
            d.act('走梯', 调查员=R, 梯='东', 做法='穿门', 门记='', reject=True)
