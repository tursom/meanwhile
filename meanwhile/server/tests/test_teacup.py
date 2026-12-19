"""杯底月食：转动明半与边孔，末次摆法决定印相。"""
import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_teacup_proof_and_early_bell():
    with ephemeral_server() as server:
        d = Desk(server, 'teacup', 'investigator')
        r = ref('investigator')
        for view in ('Fireside', 'RedLightAlbum', 'DevelopedPrint'):
            assert not d.read(view, investigator=r)
        d.act('PullOutTray', investigator=r, check_id='tray', reject=True)
        d.act('Start', author=True, investigator=r, name='桐谷澄')
        check, = d.act('PullOutTray', investigator=r, check_id='tray')
        row, = d.read('rules.investigation.CheckHistory', investigator=r)
        assert row['target'] == 55 and 1 <= row['roll'] == check['roll'] <= 100
        assert row['success'] == check['success'] == (row['roll'] <= 55)
        d.act('PullOutTray', investigator=r, check_id='again', reject=True)
        if not check['success']:
            assert '兔北' not in d.read('Fireside', investigator=r)[0]['pinhole_positions']
            d.act('TakePinholeRubbings', investigator=r)
        d.act('TakePinholeRubbings', investigator=r, reject=True)
        d.act('ExposeTestStrip', investigator=r)
        desk, = d.read('Fireside', investigator=r)
        assert '兔北' in desk['pinhole_positions'] and '漆黑' in desk['test_strip']
        assert desk['ticks_left'] == (4 if check['success'] else 3)
        d.act('RingBell', investigator=r, reject=True)
        d.act('ProjectStackedCups', investigator=r, first_cup='兔', first_direction='西', second_cup='兔', second_direction='南', reject=True)
        bad, = d.act('ProjectStackedCups', investigator=r, first_cup='兔', first_direction='西', second_cup='鹭', second_direction='北')
        good, = d.act('ProjectStackedCups', investigator=r, first_cup='鲤', first_direction='南', second_cup='兔', second_direction='西')
        assert (bad['moon_face'], bad['rim_star']) == ('西北角明', '西')
        assert (good['moon_face'], good['rim_star']) == ('全食', '西')
        assert d.read('RedLightAlbum', investigator=r) == [bad, good]
        assert not d.read('DevelopedPrint', investigator=r)
        d.act('RingBell', investigator=r)
        assert '展签改作' in d.read('DevelopedPrint', investigator=r)[0]['after_door_opens']
        d.act('RingBell', investigator=r, reject=True)


@pytest.mark.parametrize('last, ending', [('西', '不能入藏'), ('北', '沿用旧签')])
def test_teacup_zero_uses_last_sample(last, ending):
    with ephemeral_server() as server:
        d = Desk(server, 'teacup', 'investigator')
        r = ref('investigator')
        d.act('Start', author=True, investigator=r, name='桐谷澄')
        d.act('PullOutTray', investigator=r, check_id='tray')
        for direction in ('北', '东', '西', '北', last):
            d.act('ProjectStackedCups', investigator=r, first_cup='兔', first_direction='北', second_cup='鲤', second_direction=direction)
        samples = d.read('RedLightAlbum', investigator=r)
        assert [s['moon_face'] for s in samples[:4]] == ['东北角明', '东半明', '全食', '东北角明']
        assert samples[2]['rim_star'] == '北'
        assert d.read('Fireside', investigator=r)[0]['ticks_left'] == 0
        assert ending in d.read('DevelopedPrint', investigator=r)[0]['after_door_opens']
        d.act('ExposeTestStrip', investigator=r, reject=True)
        d.act('ProjectStackedCups', investigator=r, first_cup='兔', first_direction='西', second_cup='鲤', second_direction='南', reject=True)
        assert d.read('RedLightAlbum', investigator=r) == samples
