"""没有出生记录的人：担保只走一跳，原件不跟着记忆改写。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_birthmark_witnesses_and_last_shift():
    with ephemeral_server() as server:
        d = Desk(server, 'birthmark', 'investigator')
        r = ref('investigator')
        for view in ('核卷台', '四席', '末班'):
            assert not d.read(view, 调查员=r)
        d.act('响铃', 调查员=r, reject=True)
        d.act('开局', 调查员=r, 姓名='葛棠声', author=True)
        check, = d.act('调底册', 调查员=r, 单号='ledger')
        row, = d.read('rules.investigation.记录', 调查员=r)
        assert row['目标'] == 55 and 1 <= row['点数'] == check['点数'] <= 100
        assert row['成功'] == check['成功'] == (row['点数'] <= 55)
        d.act('调底册', 调查员=r, 单号='again', reject=True)
        if not row['成功']:
            d.act('核副卷', 调查员=r)
        playback, = d.act('传证', 调查员=r, 发话='佟姨', 听者='卢冬', 方式='播放录音')
        reverse, = d.act('传证', 调查员=r, 发话='卢冬', 听者='佟姨', 方式='当面作保')
        assert playback['现在'] == '蓝盆' and reverse['现在'] == '红盆'
        d.act('移联', 调查员=r, 交给='卢冬')
        first, = d.act('响铃', 调查员=r)
        assert first['自发'] and first['现在'] == '蓝盆'
        d.act('移联', 调查员=r, 交给='余岸')
        live, = d.act('传证', 调查员=r, 发话='佟姨', 听者='卢冬', 方式='当面作保')
        assert live['先前'] == '蓝盆' and live['现在'] == '红盆'
        assert d.read('四席', 调查员=r)[0]['金檀'] == '蓝盆'
        d.act('出具', 调查员=r, 主张='合证补生', reject=True)
        second, = d.act('响铃', 调查员=r)
        assert second['自发'] and second['现在'] == '蓝盆'
        seats, = d.read('四席', 调查员=r)
        assert seats['换词次数'] == seats['红票数'] == 2
        d.act('出具', 调查员=r, 主张='合证补生', reject=True)
        d.act('出具', 调查员=r, 主张='沿号续任')
        end, = d.read('末班', 调查员=r)
        assert '末班' in end['身份'] and '交给鹭' in end['交箱']
        d.act('移联', 调查员=r, 交给='佟姨', reject=True)
        d.act('出具', 调查员=r, 主张='公示全簿', reject=True)
        desk, = d.read('核卷台', 调查员=r)
        assert desk['余签'] == 1 + int(row['成功']) and '红盆收鞋' in desk['原联正面']


def test_birthmark_chain_and_public_register():
    with ephemeral_server() as server:
        d = Desk(server, 'birthmark', 'investigator')
        r = ref('investigator')
        d.act('开局', 调查员=r, 姓名='葛棠声', author=True)
        d.act('移联', 调查员=r, 交给='佟姨')
        d.act('响铃', 调查员=r)
        d.act('响铃', 调查员=r)
        d.act('响铃', 调查员=r, reject=True)
        link = dict(调查员=r, 发话='卢冬', 听者='金檀', 方式='当面作保')
        for _ in range(5):
            note, = d.act('传证', **link)
            assert note['原话'] == note['现在'] == '红盆'
        d.act('传证', **link, reject=True)
        d.act('出具', 调查员=r, 主张='公示全簿', reject=True)
        d.act('核副卷', 调查员=r)
        assert d.read('核卷台', 调查员=r)[0]['余签'] == 0
        assert d.read('四席', 调查员=r)[0]['红票数'] == 4
        d.act('出具', 调查员=r, 主张='沿号续任', reject=True)
        d.act('出具', 调查员=r, 主张='公示全簿')
        end, = d.read('末班', 调查员=r)
        assert '新旧姓名' in end['公告'] and '没来' in end['交箱']
