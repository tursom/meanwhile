"""逆行子午线：同一份声册的收件人决定次站能否并救和终站播权。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


@pytest.mark.parametrize('first', ['林棹', '贝娜'])
def test_meridian_four_stations(first):
    with ephemeral_server() as server:
        d = Desk(server, 'meridian', 'investigator')
        r = ref('investigator')
        split = first == '林棹'
        for view in ('CalibrationConsole', 'HandoverLog', 'Epilogue'):
            assert not d.read(view, investigator=r)
        d.act('InspectStation', investigator=r, check_id='early', reject=True)
        d.act('Start', author=True, investigator=r, name='郁时澜')
        chips = 3
        for chapter, dial in enumerate((8, -8, 4, -5 if split else -4), 1):
            state, = d.read('CalibrationConsole', investigator=r)
            assert state['chapter'] == chapter and state['silver_cores'] == chips and state['attempts'] == 0
            assert state['residual_offset'] == (-10 if split and chapter == 4 else -8)
            d.act('TestDial', investigator=r, dial_seconds=dial, reject=True)
            check, = d.act('InspectStation', investigator=r, check_id=f'visit{chapter}')
            assert 1 <= check['roll'] <= 100 and check['target'] == 55
            assert check['success'] == (check['roll'] <= 55)
            chips += int(check['success'])
            d.act('InspectStation', investigator=r, check_id='repeat', reject=True)
            d.act('SealMeridian', investigator=r, command='断轴', reject=True)
            if chapter == 1:
                d.act('TestDial', investigator=r, dial_seconds=9, reject=True)
                result, = d.act('TestDial', investigator=r, dial_seconds=1)
                assert result == dict(dial_seconds=1, residual_offset=-7, cores_burned=1)
                chips -= 1
                d.act('SendDispatch', investigator=r, recipient=first, message='声册', save_both=False, reject=True)
            result, = d.act('TestDial', investigator=r, dial_seconds=dial)
            assert result['residual_offset'] == result['cores_burned'] == 0
            d.act('TestDial', investigator=r, dial_seconds=dial, reject=True)
            if chapter == 4:
                break
            d.act('SealMeridian', investigator=r, command='断轴', reject=True)
            who, what = ('贝娜', '时谱') if chapter == 2 else (first, '声册')
            both = chapter == 2 and split
            if chapter == 1 or (chapter == 2 and not split):
                d.act('SendDispatch', investigator=r, recipient=who, message=what, save_both=True, reject=True)
            receipt, = d.act('SendDispatch', investigator=r, recipient=who, message=what, save_both=both)
            chips += int(who == '贝娜') - 2 * both
            assert receipt['remaining_cores'] == chips and receipt['dispatch_details'] == f'{who}·{what}'

        book, = d.read('HandoverLog', investigator=r)
        assert book['conch_bay_dispatch'] == f'{first}·声册' and book['alliance_has_voice_register'] == split
        assert book['red_islet_outcome'] == ('人港俱在' if split else '港在，人留在差中')
        assert d.read('CalibrationConsole', investigator=r)[0]['dual_rescue_count'] == int(split)
        d.act('SendDispatch', investigator=r, recipient=first, message='声册', save_both=False, reject=True)
        d.act('SealMeridian', investigator=r, command='量局独播' if split else '盟声局谱', reject=True)
        order = '盟声局谱' if split else '量局独播'
        d.act('SealMeridian', investigator=r, command=order)
        d.act('SealMeridian', investigator=r, command='断轴', reject=True)
        d.act('InspectStation', investigator=r, check_id='late', reject=True)
        assert d.read('Epilogue', investigator=r)[0]['command'] == order
        assert d.read('CalibrationConsole', investigator=r)[0]['silver_cores'] == chips - (2 if split else 1)
        assert len(d.read('rules.investigation.CheckHistory', investigator=r)) == 4


def test_meridian_hand_crank_after_last_chip():
    with ephemeral_server() as server:
        d = Desk(server, 'meridian', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='郁时澜')
        for i, dial in enumerate((8, -8, 4, -4)):
            d.act('InspectStation', investigator=r, check_id=f'hand{i}')
            chips = d.read('CalibrationConsole', investigator=r)[0]['silver_cores']
            for n in range(chips + 1):
                trial, = d.act('TestDial', investigator=r, dial_seconds=1)
                assert trial['cores_burned'] == int(n < chips)
            d.act('TestDial', investigator=r, dial_seconds=dial)
            if i == 0:
                d.act('SendDispatch', investigator=r, recipient='林棹', message='声册', save_both=False)
            elif i < 3:
                d.act('SendDispatch', investigator=r, recipient='贝娜', message='时谱', save_both=True, reject=True)
                d.act('SendDispatch', investigator=r, recipient='贝娜', message='时谱', save_both=False)
        d.act('SealMeridian', investigator=r, command='盟声局谱', reject=True)
        d.act('SealMeridian', investigator=r, command='断轴')
        assert d.read('Epilogue', investigator=r)[0]['command'] == '断轴'
