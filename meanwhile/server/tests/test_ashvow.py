"""守灰人的遗嘱：同样的三声，早一拍和晚一拍。"""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_ashvow_last_beat_for_the_name():
    with ephemeral_server() as server:
        d = Desk(server, 'ashvow', 'investigator')
        r = ref('investigator')
        for view in ('KilnRoom', 'WillReceipt', 'rules.investigation.Profile', 'rules.investigation.CheckHistory'):
            assert not d.read(view, investigator=r)
        d.act('DecipherWill', investigator=r, check_id='early', reject=True)
        d.act('Start', author=True, investigator=r, name='尹书棠')
        check, = d.act('DecipherWill', investigator=r, check_id='ink')
        record, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert 1 <= check['roll'] == record['roll'] <= 100
        assert check['success'] == record['success'] == (record['roll'] <= 55)
        assert record['target'] == 55 and record['lost_sanity'] == 0
        assert d.read('KilnRoom', investigator=r)[0]['beats_remaining'] == (8 if check['success'] else 7)
        d.act('ExamineItem', investigator=r, item='账页')
        d.act('ExamineItem', investigator=r, item='账页', reject=True)
        d.act('SingMotif', investigator=r, motif='尺', reject=True)
        d.act('ExamineItem', investigator=r, item='钱袋')
        if check['success']:
            d.act('ListenToBeat', investigator=r)
        d.act('SingMotif', investigator=r, motif='尺')  # 两响时唱错，仍可在下一轮唱尺
        room, = d.read('KilnRoom', investigator=r)
        assert (room['beats_remaining'], room['current_strikes'], room['response_count']) == (4, 3, 0)
        d.act('BurnName', investigator=r, reject=True)
        for flower in '剪尺梭':
            d.act('SingMotif', investigator=r, motif=flower)
        room, = d.read('KilnRoom', investigator=r)
        assert room['beats_remaining'] == 1 and room['response_count'] == 3 and '冯秋纫' in room['ledger_page']
        d.act('BurnName', investigator=r)
        room, = d.read('KilnRoom', investigator=r)
        assert room['beats_remaining'] == 0 and '□□□' in room['ledger_page']
        assert d.read('WillReceipt', investigator=r)[0]['burned_name'] == '冯秋纫'
        d.act('PreserveName', investigator=r, reject=True)


def test_ashvow_spend_last_beat_on_evidence_and_keep_name():
    with ephemeral_server() as server:
        d = Desk(server, 'ashvow', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='尹书棠')
        check, = d.act('DecipherWill', investigator=r, check_id='ink')
        for item in ('钱袋', '绣屏'):
            d.act('ExamineItem', investigator=r, item=item)
        if check['success']:
            d.act('ListenToBeat', investigator=r)
        d.act('ListenToBeat', investigator=r)
        for flower in '剪尺梭':
            d.act('SingMotif', investigator=r, motif=flower)
        d.act('ExamineItem', investigator=r, item='账页')
        assert d.read('KilnRoom', investigator=r)[0]['beats_remaining'] == 0
        d.act('BurnName', investigator=r, reject=True)
        d.act('PreserveName', investigator=r)
        end, = d.read('WillReceipt', investigator=r)
        assert end['burned_name'] == '' and '合立了碑' in end['aftermath']
        d.act('PreserveName', investigator=r, reject=True)
