"""车票背面的国境：压线换车、签名与孔位。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def rub(d, serial):
    before, = d.read('站钟', 调查员=R)
    roll, = d.act('取拓', 调查员=R, 单号=serial)
    after, = d.read('站钟', 调查员=R)
    assert roll['目标'] == 55 and 1 <= roll['点数'] <= 100
    assert roll['成功'] == (roll['点数'] <= 55) and after['拓文']
    elapsed = (after['时'] - before['时']) * 60 + after['分'] - before['分']
    assert elapsed == (2 if roll['成功'] else 4)


@pytest.mark.parametrize(('stamp', 'train', 'hole'), [('齿印', '穿岭', 1), ('帆印', '浮桥', 2)])
def test_two_names_catch_the_connection_even_on_failed_rubbings(stamp, train, hole):
    with ephemeral_server() as server:
        d = Desk(server, 'timetable', 'investigator')
        assert all(not d.read(v, 调查员=R) for v in ('站钟', '票背', '交界公报'))
        d.act('取拓', 调查员=R, 单号='zero', reject=True)
        d.act('开局', author=True, 调查员=R, 姓名='黎涟初')
        d.act('出关', 调查员=R, 印=stamp, reject=True)
        rub(d, 'wind')
        d.act('交界', 调查员=R, 孔号=1, reject=True)
        d.act('出关', 调查员=R, 印=stamp)
        rub(d, 'falls')
        d.act('通关', 调查员=R, 谁='桓荞', 方式='明签')
        d.act('通关', 调查员=R, 谁='桓荞', 方式='封签', reject=True)
        d.act('换线', 调查员=R, 车='运盐', reject=True)
        d.act('通关', 调查员=R, 谁='铃陌', 方式='明签')
        rub(d, 'port')
        d.act('换线', 调查员=R, 车='浮桥' if train == '穿岭' else '穿岭', reject=True)
        d.act('换线', 调查员=R, 车=train)
        rub(d, 'island')
        if train == '浮桥':
            if d.read('站钟', 调查员=R)[0]['分'] == 58:
                d.act('试孔', 调查员=R, 孔号=hole)
            clock, = d.read('站钟', 调查员=R)
            assert (clock['时'], clock['分']) == (7, 0)
        assert d.read('站钟', 调查员=R)[0]['告示'] == '双孔'
        d.act('交界', 调查员=R, 孔号=0, reject=True)
        d.act('交界', 调查员=R, 孔号=hole)
        end, = d.read('交界公报', 调查员=R)
        assert (end['正门'], end['副门']) == ('井台', '旧渡') and '两人' in end['旅客存根']
        d.act('交界', 调查员=R, 孔号=hole, reject=True)
        d.act('试孔', 调查员=R, 孔号=1, reject=True)
        assert len(d.read('rules.investigation.记录', 调查员=R)) == 4


@pytest.mark.parametrize('late', [False, True])
def test_sealed_pilot_or_missed_connection_forces_salt_train(late):
    with ephemeral_server() as server:
        d = Desk(server, 'timetable', 'investigator')
        d.act('开局', author=True, 调查员=R, 姓名='黎涟初')
        rub(d, 'wind')
        if late:
            for _ in range(2):
                sample, = d.act('试孔', 调查员=R, 孔号=6)
                assert sample['水痕'] == '盐场'
            d.act('试孔', 调查员=R, 孔号=6, reject=True)
        d.act('出关', 调查员=R, 印='帆印')
        rub(d, 'falls')
        d.act('通关', 调查员=R, 谁='铃陌', 方式='明签' if late else '封签')
        d.act('通关', 调查员=R, 谁='桓荞', 方式='明签')
        ticket, = d.read('票背', 调查员=R)
        assert ticket['接驳'] == ('06:44' if late else '06:30')
        rub(d, 'port')
        d.act('换线', 调查员=R, 车='浮桥', reject=True)
        d.act('换线', 调查员=R, 车='运盐')
        rub(d, 'island')
        assert d.read('站钟', 调查员=R)[0]['告示'] == '单孔或破版'
        sample, = d.act('试孔', 调查员=R, 孔号=3)
        assert sample['水痕'] == ('旧渡' if late else '井台')
        d.act('交界', 调查员=R, 孔号=0 if late else 3)
        end, = d.read('交界公报', 调查员=R)
        assert end['副门'] == '无'
        if late:
            assert end['操作'] == '破版' and '盐风埋井' in end['井渡']
        else:
            assert end['正门'] == '井台' and '铃陌自由' in end['旅客存根']
