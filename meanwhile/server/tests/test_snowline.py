"""雪线以上：进山、错峰和无人替你走的回程。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


R = ref('investigator')


def step(d, move, foil=False):
    d.act('PlanMove', investigator=R, planned_move=move, deploy_foil=foil)
    d.act('ResolveGust', investigator=R)


def test_snowline_split_rescue_and_core():
    with ephemeral_server() as server:
        d = Desk(server, 'snowline', 'investigator')
        for view in ('WindPass', 'BothRoutes', 'RollCall'):
            assert not d.read(view, investigator=R)
        d.act('ResolveGust', investigator=R, reject=True)
        d.act('Start', author=True, investigator=R, name='陆葵宁')
        d.act('ResolveGust', investigator=R, reject=True)
        check, = d.act('InspectFrost', investigator=R, check_id='sheet1')
        record, = d.read('rules.investigation.CheckHistory', investigator=R)
        assert record['target'] == 55 and record['roll'] == check['roll']
        assert record['success'] == (check['roll'] <= 55)
        d.act('InspectFrost', investigator=R, check_id='sheet2', reject=True)
        for layer in (2, 3):
            step(d, '上行', True)
            wind, = d.read('WindPass', investigator=R)
            assert (wind['last_gust_level'], wind['incoming_gust_level'], wind['last_gust_cover']) == (layer, layer + 1, '两人共遮')
        assert wind['foil_remaining'] == int(record['success']) and wind['qi_lan_next_level'] == 2
        d.act('ShareOxygen', investigator=R, requested_task='取芯')
        d.act('ShareOxygen', investigator=R, requested_task='救人', reject=True)
        assert d.read('WindPass', investigator=R)[0]['qi_lan_next_level'] == 4
        d.act('TakeSled', investigator=R)
        d.act('PlanMove', investigator=R, planned_move='上行', deploy_foil=False, reject=True)
        step(d, '下撤')
        s, = d.read('BothRoutes', investigator=R)
        assert (s['my_level'], s['my_warmth'], s['my_oxygen'], s['qi_level'], s['qi_warmth'], s['qi_oxygen']) == (2, 5, 4, 4, 6, 5)
        assert s['crystal_core'] == '戚澜' and d.read('WindPass', investigator=R)[0]['incoming_gust_level'] == 5
        step(d, '下撤')
        step(d, '下撤')
        assert not d.read('RollCall', investigator=R)
        for _ in range(2):
            d.act('ResolveGust', investigator=R)
        assert d.read('RollCall', investigator=R) == [dict(investigator_back_at_camp=True, qi_lan_back_at_camp=True, tang_wei='活着回营', crystal_core='送达营地')]
        d.act('ResolveGust', investigator=R, reject=True)


@pytest.mark.parametrize('entrust', [False, True])
def test_snowline_commitment_changes_solo_return(entrust):
    with ephemeral_server() as server:
        d = Desk(server, 'snowline', 'investigator')
        d.act('Start', author=True, investigator=R, name='陆葵宁')
        if entrust:
            d.act('ShareOxygen', investigator=R, requested_task='救人')
        step(d, '上行', True)
        step(d, '上行', True)
        d.act('PlanMove', investigator=R, planned_move='上行', deploy_foil=True, reject=True)
        step(d, '上行')
        for _ in range(3):
            step(d, '下撤')
        s, = d.read('BothRoutes', investigator=R)
        assert (s['my_level'], s['my_warmth'], s['my_oxygen']) == (1, 0, 0 if entrust else 2)
        end, = d.read('RollCall', investigator=R)
        assert not end['investigator_back_at_camp'] and end['qi_lan_back_at_camp'] and end['crystal_core'] == '遗在途中'
        assert end['tang_wei'] == ('活着回营' if entrust else '封在三层')
        d.act('PlanMove', investigator=R, planned_move='下撤', deploy_foil=False, reject=True)
