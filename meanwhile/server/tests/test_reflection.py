"""昨日的指纹：隔室递词，正副钟对照。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_reflection_direction_and_verdict():
    with ephemeral_server() as server:
        d = Desk(server, 'reflection', 'investigator')
        r = ref('investigator')
        for view in ('工房', '盲证簿', '判后'):
            assert not d.read(view, 调查员=r)
        d.act('比指纹', 调查员=r, 单号='card01', reject=True)
        d.act('开局', author=True, 调查员=r, 姓名='纪雪屏')
        d.act('设盲', 调查员=r, 收条人='靛袖', 密词='早潮', reject=True)
        check, = d.act('比指纹', 调查员=r, 单号='card01')
        row, = d.read('rules.investigation.记录', 调查员=r)
        assert row['目标'] == 55 and 1 <= row['点数'] == check['点数'] <= 100
        assert row['成功'] == check['成功'] == (row['点数'] <= 55) and row['扣理智'] == 0
        room, = d.read('工房', 调查员=r)
        assert '靛袖相合' in room['比对'] and room['余电'] == 5 + int(row['成功'])
        d.act('比指纹', 调查员=r, 单号='again', reject=True)
        verdict = dict(调查员=r, 工号='两人联署', 正钟='留钟')
        for i, (who, bell, word, blue, white) in enumerate([
            ('靛袖', '静默', '青李', '青李', ''),
            ('靛袖', '正钟', '黄杏', '黄杏', '黄杏'),
            ('白袖', '正钟', '苦橙', '', '苦橙'),
        ]):
            d.act('设盲', 调查员=r, 收条人=who, 密词=word)
            d.act('设盲', 调查员=r, 收条人=who, 密词='掉包', reject=True)
            d.act('签裁书', **verdict, reject=True)
            assert len(d.read('盲证簿', 调查员=r)) == i
            result, = d.act('开封', 调查员=r, 试法=bell)
            assert result == d.read('盲证簿', 调查员=r)[-1]
            assert (result['靛袖答'], result['白袖答']) == (blue, white)
            if i == 0:
                d.act('签裁书', **verdict, reject=True)
        d.act('签裁书', **verdict)
        end, = d.read('判后', 调查员=r)
        assert '平分' in end['生计'] and '靛袖' in end['记忆']
        assert ('船离了岸' in end['夜渡']) == row['成功']
        d.act('设盲', 调查员=r, 收条人='白袖', 密词='尾声', reject=True)
        d.act('签裁书', **verdict, reject=True)


def test_reflection_last_charge():
    with ephemeral_server() as server:
        d = Desk(server, 'reflection', 'investigator')
        r = ref('investigator')
        d.act('开局', author=True, 调查员=r, 姓名='纪雪屏')
        d.act('比指纹', 调查员=r, 单号='print')
        n = d.read('工房', 调查员=r)[0]['余电']
        for i in range(n - 1):
            d.act('设盲', 调查员=r, 收条人='靛袖', 密词=str(i))
            if i == n - 2:
                d.act('开封', 调查员=r, 试法='正钟', reject=True)
            result, = d.act('开封', 调查员=r, 试法='副钟' if i == 0 else '静默')
            assert result['白袖答'] == '' and result['轮次'] == i + 1
        d.act('设盲', 调查员=r, 收条人='靛袖', 密词='多一张', reject=True)
        d.act('签裁书', 调查员=r, 工号='封存工号', 正钟='拆簧')
        end, = d.read('判后', 调查员=r)
        assert '托管' in end['生计'] and '换钟' in end['夜渡']
