"""紫丁香案卷：套验只读上页，会签只能选两份。"""
from meanwhile.server.tests.story_desk import Desk, ref
from meanwhile.server.testing import ephemeral_server


def test_lilac_two_layers_for_inspection():
    with ephemeral_server() as server:
        d = Desk(server, 'lilac', 'investigator')
        r = ref('investigator')
        for view in ('ReviewRoom', 'Photographs', 'Receipt'):
            assert not d.read(view, investigator=r)
        d.act('InspectSeal', investigator=r, check_id='early', reject=True)
        d.act('Start', author=True, investigator=r, name='浅井千冬')
        d.act('OverlayPages', investigator=r, top_page='绳', bottom_page='人', reject=True)
        roll, = d.act('InspectSeal', investigator=r, check_id='lilacSeal')
        row, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert row['target'] == 55 and 1 <= row['roll'] == roll['roll'] <= 100
        assert roll['success'] == (row['roll'] <= 55) and row['lost_sanity'] == 0
        d.act('InspectSeal', investigator=r, check_id='again', reject=True)
        d.act('OverlayPages', investigator=r, top_page='绳', bottom_page='绳', reject=True)
        first, = d.act('OverlayPages', investigator=r, top_page='绳', bottom_page='人')
        assert first['layer'] == '初记' and '铝箍' in first['handwriting']
        d.act('CountersignPage', investigator=r, page='人', reject=True)
        d.act('OverlayPages', investigator=r, top_page='人', bottom_page='门')
        for page in ('绳', '人'):
            d.act('CountersignPage', investigator=r, page=page)
        d.act('SubmitReport', investigator=r, disposition='移送监察', reject=True)
        last, = d.act('OverlayPages', investigator=r, top_page='绳', bottom_page='门')
        assert last['layer'] == '批注' and '出库簿' in last['handwriting']
        room, = d.read('ReviewRoom', investigator=r)
        assert room['rope_page'] == '两层' and room['seals_remaining'] == int(roll['success'])
        d.act('SubmitReport', investigator=r, disposition='移送监察')
        assert '回避' in d.read('Receipt', investigator=r)[0]['consequence']
        d.act('SubmitReport', investigator=r, disposition='留卷待查', reject=True)
        d.act('OverlayPages', investigator=r, top_page='门', bottom_page='人', reject=True)
        assert d.read('ReviewRoom', investigator=r) == [room]


def test_lilac_repeat_costs_a_seal_and_third_signature_is_refused():
    with ephemeral_server() as server:
        d = Desk(server, 'lilac', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='浅井千冬')
        d.act('InspectSeal', investigator=r, check_id='seal')
        count = d.read('ReviewRoom', investigator=r)[0]['seals_remaining']
        assert count in (3, 4)
        for page in ('门', '绳', '人', '门')[:count]:
            d.act('OverlayPages', investigator=r, top_page=page, bottom_page='人' if page == '门' else '门')
        photos = d.read('Photographs', investigator=r)
        assert len(photos) == count and photos[0]['layer'] == '批注'
        if count == 4:
            assert photos[0]['handwriting'] == photos[3]['handwriting']
        d.act('OverlayPages', investigator=r, top_page='绳', bottom_page='人', reject=True)
        d.act('CountersignPage', investigator=r, page='门')
        d.act('CountersignPage', investigator=r, page='门', reject=True)
        d.act('CountersignPage', investigator=r, page='绳')
        d.act('CountersignPage', investigator=r, page='人', reject=True)
        d.act('SubmitReport', investigator=r, disposition='订正通报')
        assert '撤回' in d.read('Receipt', investigator=r)[0]['consequence']
