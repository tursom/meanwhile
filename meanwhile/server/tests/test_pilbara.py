"""《井下无风》：同一名调查员的营地钟、井表和共用检定簿。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


ACTOR = ref('investigator')


def start(server, opening='降落红土', **custom):
    desk = Desk(server, 'pilbara', 'investigator')
    assert not desk.read('现场', 调查员=ACTOR)
    form = dict(调查员=ACTOR, 开场=opening, 姓名='陆沉', 年龄=29, 职业='矿业安全审计员', 理智=65, 侦查=55,
                聆听=50, 地质与工程=45, 性格=dict(t='list', v=[]), 额外装备=dict(t='list', v=[]), 补充='', 迪伦在场=True)
    desk.act('报到', author=True, **(form | custom))
    return desk


def read(desk, view='现场'):
    row, = desk.read(view, 调查员=ACTOR)
    return row


@pytest.mark.parametrize('steps', [(61,), (2, 27, 1, 31)])
def test_pilbara_heat_water_and_seal(steps):
    with ephemeral_server() as server:
        d = start(server)
        site = read(d)
        assert (site['第几天'], site['时'], site['分'], site['地点']) == (1, 17, 40, '停机坪')
        assert (site['体力'], site['水分'], site['压力'], site['错时']) == (86, 72, 15, 0)
        assert read(d, '井表') == dict(完整度=68, 压差=-8, 依据='初测')
        d.act('计时', 调查员=ACTOR, 分钟=0, 气温=41, 躺卧=False, reject=True)
        for minutes in steps:
            d.act('计时', 调查员=ACTOR, 分钟=minutes, 气温=41, 躺卧=False)
        site = read(d)
        assert (site['时'], site['分'], site['体力'], site['水分']) == (18, 41, 79, 66)
        assert read(d, '井表')['压差'] == -10
        d.act('复测封印', 调查员=ACTOR, 完整度=70, 依据='第二次回波')
        d.act('计时', 调查员=ACTOR, 分钟=359, 气温=27, 躺卧=False)
        assert read(d)['水分'] == 30 and not read(d)['脱水'] and read(d, '井表')['压差'] == -10
        alarm, = d.act('计时', 调查员=ACTOR, 分钟=30, 气温=27, 躺卧=False)
        assert alarm['新脱水'] and read(d)['脱水'] and read(d)['第几天'] == 2
        d.act('饮水', 调查员=ACTOR)
        assert read(d)['水分'] == 52 and not read(d)['脱水']
        d.act('复测封印', 调查员=ACTOR, 完整度=69, 依据='边缘又裂开了')
        d.act('计时', 调查员=ACTOR, 分钟=4320, 气温=36, 躺卧=False)
        assert read(d, '井表')['压差'] == -45 and read(d)['水分'] == read(d)['体力'] == 0


def test_pilbara_night_shift_disagreement_and_cage():
    with ephemeral_server() as server:
        d = start(server, '夜班哨声', 迪伦在场=False, 额外装备=dict(t='list', v=[dict(t='str', v='录音笔')]))
        site = read(d)
        assert (site['第几天'], site['时'], site['分'], site['地点']) == (2, 2, 15, '宿舍')
        assert (site['体力'], site['水分'], site['压力'], site['错时']) == (68, 64, 42, 15)
        assert read(d, '井表') == dict(完整度=52, 压差=-24, 依据='初测')
        assert read(d, '简报')['额外装备'] == ['录音笔']
        for minutes in (4, 6):
            d.act('计时', 调查员=ACTOR, 分钟=minutes, 气温=24, 躺卧=True)
        d.act('定神', 调查员=ACTOR)
        d.act('饮水', 调查员=ACTOR)
        d.act('饮水', 调查员=ACTOR)
        d.act('饮水', 调查员=ACTOR, reject=True)
        assert (read(d)['体力'], read(d)['压力'], read(d)['水分']) == (78, 22, 100)
        for source, words in [('米克', '先找汤米'), ('万斯', '不能再等'), ('迪伦', '没听见')]:
            d.act('记一笔', 调查员=ACTOR, 页号=source, 出处=source, 议题='封井', 原文=words, reject=source == '迪伦')
        assert [r['原文'] for r in d.read('口供与物证', 调查员=ACTOR)] == ['先找汤米', '不能再等']
        d.act('移动', 调查员=ACTOR, 去往='裂隙腔', reject=True)
        for place in ['广场', '钻台', '罐笼']:
            d.act('移动', 调查员=ACTOR, 去往=place)
        assert read(d, '踏勘')['地点'] == '罐笼'
        d.act('核验', 调查员=ACTOR, 项目='无线电', 具备=True)
        for item in ['绞车权限', '强光', '无线电']:
            if item != '绞车权限':
                d.act('核验', 调查员=ACTOR, 项目=item, 具备=False)
            d.act('移动', 调查员=ACTOR, 去往='裂隙腔', reject=True)
            d.act('核验', 调查员=ACTOR, 项目=item, 具备=True)
        d.act('移动', 调查员=ACTOR, 去往='裂隙腔')
        assert read(d)['地点'] == '裂隙腔' and read(d)['已过分钟'] == 10
        d.act('核验', 调查员=ACTOR, 项目='无线电', 具备=False)
        d.act('移动', 调查员=ACTOR, 去往='罐笼')


def test_pilbara_d100_uses_pre_roll_scores_and_preserves_history():
    with ephemeral_server() as server:
        d = start(server, '夜班哨声', 侦查=83, 聆听=21, 地质与工程=57, 理智=35)
        for trace, flash in [('触碰岩芯', False), ('读反写笔记', True), ('目睹浮雕', False)]:
            result, = d.act('接触', 调查员=ACTOR, 所遇=trace)
            assert result['新闪回'] is flash
        assert read(d)['错时'] == 60 and read(d)['闪回']
        expected = []
        for skill, target in [('侦查', 83), ('聆听', 21), ('地质与工程', 57)]:
            receipts = d.act('调查', 调查员=ACTOR, 单号=f'r{len(expected)}', 技能项=skill, 缘由='对照原始记录')
            roll = next(r for r in receipts if '点数' in r)
            assert roll['扣理智'] == 0 and roll['目标'] == target
            hint = next(r for r in receipts if '可给细节' in r)
            assert hint['可给细节'] == (roll['点数'] <= target)
            expected.append((skill, target, roll['点数'], 0))
        sanity, stress, drift = 35, 42, 60
        for level, cost, strain in [('轻度', 3, 12), ('重度', 8, 25), ('重度', 8, 25)]:
            receipts = d.act('理智检定', 调查员=ACTOR, 单号=f'r{len(expected)}', 程度=level, 缘由='风道异响')
            roll = next(r for r in receipts if '点数' in r)
            failed = roll['点数'] > sanity
            loss = cost if failed else 0
            expected.append(('理智', sanity, roll['点数'], loss))
            sanity -= loss
            stress = min(100, stress + strain * failed)
            drift += 10 if failed and level == '重度' else 0
            site = read(d)
            assert (site['压力'], site['错时']) == (stress, drift)
            assert read(d, 'rules.investigation.人物')['理智'] == sanity
        history = d.read('rules.investigation.记录', 调查员=ACTOR)
        assert len(history) == len(expected) == read(d, 'rules.investigation.人物')['次数']
        for i, (row, (item, target, points, loss)) in enumerate(zip(history, expected)):
            assert row['单号'] == ref(f'r{i}')['v'] and row['序号'] == i + 1
            assert (row['项目'], row['目标'], row['点数'], row['扣理智']) == (item, target, points, loss)
            assert 1 <= points <= 100 and row['成功'] == (points <= target)
