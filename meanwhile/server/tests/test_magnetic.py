"""墙里的磁带：旧样不随风窗变短，最后一段留给回放。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_magnetic_window_changes_only_live_path():
    with ephemeral_server() as server:
        d = Desk(server, 'magnetic', 'investigator')
        r = ref('investigator')
        assert not d.read('测声台', 调查员=r) and not d.read('听证前夜', 调查员=r)
        d.act('取样', 调查员=r, reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='程砾秋')
        check, = d.act('查接头', 调查员=r, 单号='splice')
        assert check['目标'] == 55 and check['成功'] == (check['点数'] <= 55)
        assert d.read('测声台', 调查员=r)[0]['余段'] == 7 + int(check['成功'])
        d.act('查接头', 调查员=r, 单号='again', reject=True)
        d.act('反相回放', 调查员=r, reject=True)
        d.act('穿门', 调查员=r, 去处='烫衣间')
        d.act('取样', 调查员=r)
        d.act('穿门', 调查员=r, 去处='浴室', reject=True)
        d.act('穿门', 调查员=r, 去处='茶厅')
        d.act('穿门', 调查员=r, 去处='浴室')
        assert d.act('反相回放', 调查员=r)[0]['落点格'] == 9
        d.act('穿门', 调查员=r, 去处='茶厅')
        d.act('穿门', 调查员=r, 去处='烫衣间')
        desk, = d.read('测声台', 调查员=r)
        assert desk['风窗已开'] and (desk['样本格'], desk['当前程格']) == (7, 6)
        assert d.act('反相回放', 调查员=r)[0]['落点格'] == 13
        assert not d.read('测声台', 调查员=r)[0]['留下口供']
        d.act('取样', 调查员=r)
        assert d.act('反相回放', 调查员=r)[0]['落点格'] == 12
        d.act('停机', 调查员=r, 处置='交带')
        end, = d.read('听证前夜', 调查员=r)
        assert '活到了今天' in end['旧案'] and '锁梯口供' in end['今夜']
        d.act('反相回放', 调查员=r, reject=True)
        d.act('停机', 调查员=r, 处置='消磁', reject=True)


def test_magnetic_last_segment():
    with ephemeral_server() as server:
        d = Desk(server, 'magnetic', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='程砾秋')
        for _ in range(6):
            d.act('取样', 调查员=r)
        d.act('取样', 调查员=r, reject=True)
        d.act('停机', 调查员=r, 处置='消磁', reject=True)
        assert d.act('反相回放', 调查员=r)[0]['落点格'] == 10
        assert d.read('测声台', 调查员=r)[0]['余段'] == 0
        d.act('反相回放', 调查员=r, reject=True)
        d.act('停机', 调查员=r, 处置='消磁')
        end, = d.read('听证前夜', 调查员=r)
        assert '仍死于' in end['旧案'] and '泵停了' in end['今夜']
        d.act('查接头', 调查员=r, 单号='late', reject=True)
