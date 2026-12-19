"""没有出生记录的人：担保只走一跳，原件不跟着记忆改写。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_birthmark_witnesses_and_last_shift():
    with ephemeral_server() as server:
        d = Desk(server, 'birthmark', 'investigator')
        r = ref('investigator')
        for view in ('ReviewDesk', 'WitnessPanel', 'LastShift'):
            assert not d.read(view, investigator=r)
        d.act('RingBell', investigator=r, reject=True)
        d.act('Start', investigator=r, name='葛棠声', author=True)
        check, = d.act('RetrieveRegister', investigator=r, check_id='ledger')
        row, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert row['target'] == 55 and 1 <= row['roll'] == check['roll'] <= 100
        assert row['success'] == check['success'] == (row['roll'] <= 55)
        d.act('RetrieveRegister', investigator=r, check_id='again', reject=True)
        if not row['success']:
            d.act('VerifyDuplicate', investigator=r)
        playback, = d.act('RelayTestimony', investigator=r, speaker='佟姨', listener='卢冬', method='播放录音')
        reverse, = d.act('RelayTestimony', investigator=r, speaker='卢冬', listener='佟姨', method='当面作保')
        assert playback['current_statement'] == '蓝盆' and reverse['current_statement'] == '红盆'
        d.act('TransferOriginal', investigator=r, recipient='卢冬')
        first, = d.act('RingBell', investigator=r)
        assert first['spontaneous'] and first['current_statement'] == '蓝盆'
        d.act('TransferOriginal', investigator=r, recipient='余岸')
        live, = d.act('RelayTestimony', investigator=r, speaker='佟姨', listener='卢冬', method='当面作保')
        assert live['prior_statement'] == '蓝盆' and live['current_statement'] == '红盆'
        assert d.read('WitnessPanel', investigator=r)[0]['jin_tan'] == '蓝盆'
        d.act('IssueRuling', investigator=r, proposal='合证补生', reject=True)
        second, = d.act('RingBell', investigator=r)
        assert second['spontaneous'] and second['current_statement'] == '蓝盆'
        seats, = d.read('WitnessPanel', investigator=r)
        assert seats['testimony_changes'] == seats['red_vote_count'] == 2
        d.act('IssueRuling', investigator=r, proposal='合证补生', reject=True)
        d.act('IssueRuling', investigator=r, proposal='沿号续任')
        end, = d.read('LastShift', investigator=r)
        assert '末班' in end['legal_status'] and '交给鹭' in end['trunk_handover']
        d.act('TransferOriginal', investigator=r, recipient='佟姨', reject=True)
        d.act('IssueRuling', investigator=r, proposal='公示全簿', reject=True)
        desk, = d.read('ReviewDesk', investigator=r)
        assert desk['tokens_remaining'] == 1 + int(row['success']) and '红盆收鞋' in desk['original_front']


def test_birthmark_chain_and_public_register():
    with ephemeral_server() as server:
        d = Desk(server, 'birthmark', 'investigator')
        r = ref('investigator')
        d.act('Start', investigator=r, name='葛棠声', author=True)
        d.act('TransferOriginal', investigator=r, recipient='佟姨')
        d.act('RingBell', investigator=r)
        d.act('RingBell', investigator=r)
        d.act('RingBell', investigator=r, reject=True)
        link = dict(investigator=r, speaker='卢冬', listener='金檀', method='当面作保')
        for _ in range(5):
            note, = d.act('RelayTestimony', **link)
            assert note['speaker_statement'] == note['current_statement'] == '红盆'
        d.act('RelayTestimony', **link, reject=True)
        d.act('IssueRuling', investigator=r, proposal='公示全簿', reject=True)
        d.act('VerifyDuplicate', investigator=r)
        assert d.read('ReviewDesk', investigator=r)[0]['tokens_remaining'] == 0
        assert d.read('WitnessPanel', investigator=r)[0]['red_vote_count'] == 4
        d.act('IssueRuling', investigator=r, proposal='沿号续任', reject=True)
        d.act('IssueRuling', investigator=r, proposal='公示全簿')
        end, = d.read('LastShift', investigator=r)
        assert '新旧姓名' in end['announcement'] and '没来' in end['trunk_handover']
