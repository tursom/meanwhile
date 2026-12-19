"""雾港来信：同一张原片，三种收场。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_harbor_checks_and_repeatable_proof():
    with ephemeral_server() as server:
        d = Desk(server, 'harbor', 'reporter')
        r = ref('reporter')
        d.act('StartMorningEdition', author=True, investigator=r, name='许砚', spot=55)
        assert d.read('rules.investigation.Profile', investigator=r) == [dict(name='许砚', spot=55, sanity=60, count=0)]
        assert not d.read('PrintingBench', investigator=r)[0]['letter']
        d.act('InspectInRakingLight', investigator=r, check_id='spot', reject=True)
        d.act('InspectEnvelope', investigator=r)
        d.act('MakeProofPrint', investigator=r, check_id='sanity', reject=True)
        spot, = d.act('InspectInRakingLight', investigator=r, check_id='spot')
        d.act('InspectInRakingLight', investigator=r, check_id='again', reject=True)
        if not spot['success']:
            assert '第七张' not in d.read('PrintingBench', investigator=r)[0]['engraving']
            d.act('MakeNumberRubbing', investigator=r)
        desk, = d.read('PrintingBench', investigator=r)
        assert '第七张从背面' in desk['engraving'] and desk['sheets_remaining'] == (4 if spot['success'] else 3)
        sanity, = d.act('MakeProofPrint', investigator=r, check_id='sanity')
        d.act('MakeProofPrint', investigator=r, check_id='again', reject=True)
        records = d.read('rules.investigation.CheckHistory', investigator=r)
        assert [(c['sequence'], c['skill'], c['target']) for c in records] == [(1, '侦查', 55), (2, '理智', 60)]
        for row, receipt, loss in zip(records, [spot, sanity], [0, 2], strict=True):
            assert row['check_id']['id']['id'] == receipt['check_id'] and row['reason']
            assert 1 <= row['roll'] == receipt['roll'] <= 100
            assert row['success'] == receipt['success'] == (row['roll'] <= row['target'])
            assert row['lost_sanity'] == (0 if row['success'] else loss)
        person, = d.read('rules.investigation.Profile', investigator=r)
        assert person['count'] == 2 and person['sanity'] == 60 - records[1]['lost_sanity']

        d.act('TestPorthole', investigator=r, porthole_number=7, water_used='海水', reject=True)
        for water in ('海水', '清水', '海水'):
            result, = d.act('TestPorthole', investigator=r, porthole_number=1, water_used=water)
            assert d.read('DryingPrints', investigator=r)[-1] == result
        strips = d.read('DryingPrints', investigator=r)
        assert [p['cabin_number'] for p in strips] == [6, 0, 6]
        assert strips[0]['observation'] == strips[2]['observation']
        if spot['success']:
            d.act('TestPorthole', investigator=r, porthole_number=5, water_used='海水')
            assert d.read('DryingPrints', investigator=r)[-1]['cabin_number'] == 2
        d.act('TestPorthole', investigator=r, porthole_number=5, water_used='海水', reject=True)
        assert not d.read('Outcome', investigator=r)
        d.act('RetrievePassenger', investigator=r, porthole_number=5)
        end, = d.read('Outcome', investigator=r)
        assert end['cabin_number'] == 2 and '全港' in end['aftermath']
        d.act('CutNegative', investigator=r, reject=True)
        assert d.read('rules.investigation.CheckHistory', investigator=r) == records


@pytest.mark.parametrize('miss', [False, True])
def test_harbor_rubbing_without_or_after_spot(miss):
    with ephemeral_server() as server:
        d = Desk(server, 'harbor', 'reporter')
        r = ref('reporter')
        d.act('StartMorningEdition', author=True, investigator=r, name='许砚', spot=0)
        d.act('InspectEnvelope', investigator=r)
        if miss:
            d.act('InspectInRakingLight', investigator=r, check_id='spot')
            d.act('MakeProofPrint', investigator=r, check_id='sanity', reject=True)
        d.act('MakeNumberRubbing', investigator=r)
        d.act('MakeNumberRubbing', investigator=r, reject=True)
        assert len(d.read('rules.investigation.CheckHistory', investigator=r)) == int(miss)
        d.act('MakeProofPrint', investigator=r, check_id='sanity')
        assert d.read('PrintingBench', investigator=r)[0]['sheets_remaining'] == 3
        result, = d.act('TestPorthole', investigator=r, porthole_number=5, water_used='海水')
        assert result['cabin_number'] == 2 and '邵平' in result['observation']
        if miss:
            d.act('RetrievePassenger', investigator=r, porthole_number=2)
            assert d.read('Outcome', investigator=r)[0]['cabin_number'] == 5
        else:
            d.act('CutNegative', investigator=r)
            assert d.read('Outcome', investigator=r)[0]['decision'] == '剪片'
        d.act('RetrievePassenger', investigator=r, porthole_number=5, reject=True)
        d.act('TestPorthole', investigator=r, porthole_number=5, water_used='海水', reject=True)
