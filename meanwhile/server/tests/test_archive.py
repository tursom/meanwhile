"""无门档案馆：同样的两份拓本，藏人或引荐决定谁肯作证。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


@pytest.mark.parametrize('inside', [False, True])
def test_archive_four_cities(inside):
    with ephemeral_server() as server:
        d = Desk(server, 'archive', 'investigator')
        r = ref('investigator')
        assert not d.read('ReadingDesk', investigator=r) and not d.read('PledgeLedger', investigator=r)
        d.act('MakeTestPrint', investigator=r, chapter=1, same_name=True, back_to_back=True, reject=True)
        d.act('Start', author=True, investigator=r, name='蓝笙')
        d.act('HandOff', investigator=r, handoff='藏人', reject=True)
        d.act('MakeTestPrint', investigator=r, chapter=4, same_name=True, back_to_back=False, reject=True)
        names = ['尹穗', '罗斐', '苏棉', '杜岑']
        ally, end = ('衬页社', '接席') if inside else ('互证会', '公证')
        corners = 0
        for n, name in enumerate(names, 1):
            desk, = d.read('ReadingDesk', investigator=r)
            assert (desk['chapter'], desk['file_subject'], desk['has_developed_sample'], desk['has_blank_sample']) == (n, name, False, False)
            d.act('SettleCase', investigator=r, decision='拆订', reject=True)
            method = '呈验' if n == 1 or (inside and n == 4) else '私拓'
            args = dict(investigator=r, sampling=method, check_id=f'sample{n}')
            for positive in (False, True):
                printout, = d.act('MakeTestPrint', investigator=r, chapter=n, same_name=n != 2, back_to_back=positive == (n != 4))
                assert printout['developed'] == positive
                if not positive:
                    d.act('VerifySamples', **args, reject=True)
            check, = d.act('VerifySamples', **args)
            assert 1 <= check['roll'] <= 100 and check['target'] == 55
            assert check['success'] == (check['roll'] <= 55)
            corners += int(check['success'])
            desk, = d.read('ReadingDesk', investigator=r)
            gap = 0 if inside else max(0, n - 2)
            assert desk['corners_for_one_scene'] == gap and desk['clipped_corners'] == corners
            d.act('RetrieveFile', investigator=r, file_subject=names[n % 4], pledge='整段', reject=True)
            if corners < gap:
                d.act('RetrieveFile', investigator=r, file_subject=name, pledge='一景', reject=True)
                d.act('RetrieveFile', investigator=r, file_subject=name, pledge='整段')
            else:
                d.act('RetrieveFile', investigator=r, file_subject=name, pledge='一景')
                corners -= gap
            desk, = d.read('ReadingDesk', investigator=r)
            assert desk['clipped_corners'] == corners and ('越级' in desk['annotation']) == (gap > 0)
            d.act('RetrieveFile', investigator=r, file_subject=name, pledge='整段', reject=True)
            if n == 3:
                assert desk['rubbings'] == 2
                d.act('HandOff', investigator=r, handoff='互证会' if inside else '衬页社', reject=True)
            if n < 4:
                d.act('HandOff', investigator=r, handoff=['引荐' if inside else '藏人', '遮名', ally][n - 1])
        d.act('SettleCase', investigator=r, decision='公证' if inside else '接席', reject=True)
        d.act('SettleCase', investigator=r, decision=end)
        ledger, = d.read('PledgeLedger', investigator=r)
        assert ledger['alliance'] == ally and all(ledger[key] for key in ('yin_sui', 'luo_fei', 'su_mian', 'du_cen'))
        assert ('归还' if inside else '赔付') in ledger['outcome']
        d.act('SettleCase', investigator=r, decision='拆订', reject=True)
        d.act('MakeTestPrint', investigator=r, chapter=4, same_name=True, back_to_back=False, reject=True)
        assert len(d.read('rules.investigation.CheckHistory', investigator=r)) == 4
