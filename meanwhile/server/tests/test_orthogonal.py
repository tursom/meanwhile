"""Exercise the two optional GM desks against fresh v2 workspaces and real pack locks."""
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.story_desk import Desk, ref


def test_nightbus_individual_choices_and_instruments():
    with ephemeral_server() as server:
        d = Desk(server, 'nightbus', 'ward', 'passenger', 'other')
        a, b = ref('passenger'), ref('other')
        assert d.read('SignalReadings', passenger=a) == []
        d.act('InitStation', author=True, ward=ref('ward'))
        for actor, name in [(a, '甲'), (b, '乙')]:
            d.act('WakePassenger', author=True, passenger=actor, ward=ref('ward'), name=name, skill='修门', promise='接人', gesture='敲两下')
        d.act('RecordNote', passenger=a, note_id='paper1', section='body', kind='recheck', text='没松手，勾了两次')
        a_view, = d.read('PassengerView', passenger=a)
        assert a_view['name'] == '甲' and a_view['place'] == '值班宿房'
        assert not d.read('Journal', passenger=b)
        assert d.read('Journal', passenger=a)[0]['place'] == '值班宿房'
        d.act('ObserveCycle', passenger=a, setup='dark_sky', reject=True)
        d.move(a, 'sliding', 'hall', reject=True)
        d.act('std.spatial.Open', door=ref('sliding', 'edge'))
        d.move(a, 'sliding', 'hall')
        d.move(a, 'greenhouse', 'nursery')
        for setup, after in [('lamp_on', 18), ('reflector', 18), ('dark_sky', 24)]:
            receipt, = d.act('ObserveCycle', passenger=a, setup=setup)
            assert receipt['after'] == after
        assert d.read('SeedBed', passenger=a) == [dict(cycles=3, nutrient=24)] and d.read('SeedBed', passenger=b) == []
        d.move(a, 'steps', 'skylight')
        assert d.read('SignalReadings', passenger=b) == []
        # 开局 1.500 s：300,000 km 外高空信标于 0 ns 同时发出的紫/绿/红三带中，紫(0.753s)与绿(1.114s)已到，红(1.888s)在途
        rows = {r['band']: r for r in d.read('SignalReadings', passenger=a)}
        assert rows['紫带']['arrival_ns'] == 752565707 and rows['紫带']['vg_milli'] == 1328
        assert rows['绿带']['arrival_ns'] == 1113922155 and rows['绿带']['vg_milli'] == 897
        assert rows['红带']['arrival_ns'] == -1 and rows['红带']['pattern'] == ''
        assert rows['红带']['travel_ns'] == 1888247863 and rows['红带']['vg_milli'] == 529
        # 可调波数连续色散：紫外快波 k=980‰ (vg≈4.927c0) 与长波慢讯 k=100‰ (vg≈0.100c0)
        d.act('EmitSignal', passenger=a, signal_id='uv_fast', dist_m=300000000, k_milli=980, band='紫外', pattern='急报')
        d.act('EmitSignal', passenger=a, signal_id='lw_slow', dist_m=300000000, k_milli=100, band='长波', pattern='慢讯')
        d.act('EmitSignal', passenger=a, signal_id='bad_k', dist_m=3000, k_milli=1000, band='越界', pattern='x', reject=True)
        d.act('WaitUntil', passenger=a, clock_ns=1800000000)
        rows = {r['band']: r for r in d.read('SignalReadings', passenger=a)}
        assert rows['紫外']['arrival_ns'] == 1702959183 and rows['紫外']['pattern'] == '急报' and rows['紫外']['vg_milli'] == 4927
        assert rows['红带']['arrival_ns'] == -1
        assert rows['长波']['arrival_ns'] == -1 and rows['长波']['pattern'] == ''
        d.act('WaitUntil', passenger=a, clock_ns=1799999999, reject=True)
        d.act('WaitUntil', passenger=a, clock_ns=12000000000)
        rows = {r['band']: r for r in d.read('SignalReadings', passenger=a)}
        assert rows['红带']['arrival_ns'] == 1888247863 and rows['红带']['pattern'] == '短、短、长、短'
        assert rows['长波']['arrival_ns'] == 11449000000 and rows['长波']['pattern'] == '慢讯'
        # 普通小站修车棚不预挂精密对表台，未挂载时拒绝 DispatchRun
        d.move(a, 'overlook', 'platform')
        d.move(a, 'inspection', 'yard')
        d.act('DispatchRun', passenger=a, run_id='bus', speed_mps=20, round_s=3600, seal='接驳单', reject=True)
        # 山外光学钟楼/总站通过 InstallFacility 挂载后才能进行精密皮秒对表
        d.act('InstallFacility', place=ref('yard'), kind='clock_bench', initial_clock_ns=0)
        d.act('DispatchRun', passenger=a, run_id='bus', speed_mps=20, round_s=3600, seal='接驳单')
        d.act('DispatchRun', passenger=a, run_id='pod', speed_mps=200, round_s=3600, seal='快舱单')
        assert d.read('RunLog', passenger=a)[0]['delta_ps'] == -1
        d.act('UnsealRun', passenger=b, run=ref('bus'), reject=True)
        d.act('UnsealRun', passenger=a, run=ref('bus'))
        d.act('UnsealRun', passenger=a, run=ref('pod'))
        slips = {r['seal']: r for r in d.read('RunLog', passenger=a)}
        assert slips['接驳单']['delta_ps'] == 8 and slips['快舱单']['delta_ps'] == 800
        d.act('RegisterDestination', passenger=a, destination='留站', contact_tomorrow='司机')
        assert d.read('PassengerStub', passenger=a) == [dict(destination='留站', contact_tomorrow='司机')]
        assert not d.read('PassengerStub', passenger=b)


def test_nightbus_sandbox_expansion_chronicle_and_long_haul():
    with ephemeral_server() as server:
        d = Desk(server, 'nightbus', 'ward', 'passenger')
        w, a = ref('ward'), ref('passenger')
        d.act('InitStation', author=True, ward=w)
        d.act('WakePassenger', author=True, passenger=a, ward=w, name='林客', skill='修钟', promise='带早饭', gesture='敲桌角')
        assert len(d.read('WorldMap', ward=w)) == 7

        # 走出驿站，现场拓展合住圃与远山去处并连成环路
        d.act('ExpandPlace', origin=ref('platform'), place_id='garden_stop', route_id='ridge_shuttle', name='合住圃·坡道站棚', note='山背矮舱停靠点', open=True)
        d.act('ExpandPlace', origin=ref('garden_stop'), place_id='terrace', route_id='field_path', name='敞天露台田', note='入夜向黑天吐光的梯田', open=True)
        d.act('ExpandPlace', origin=ref('terrace'), place_id='bellhouse', route_id='bell_lane', name='旧钟亭', note='信号架与大站钟', open=True)
        d.act('ConnectPlaces', a=ref('bellhouse'), b=ref('garden_stop'), route_id='loop_back', open=True)
        assert len(d.read('WorldMap', ward=w)) == 10

        # 自由挂设正交物理设施，拒绝重复挂设
        d.act('InstallFacility', place=ref('terrace'), kind='seed_tray', initial_clock_ns=0)
        d.act('InstallFacility', place=ref('terrace'), kind='seed_tray', initial_clock_ns=0, reject=True)
        d.act('InstallFacility', place=ref('bellhouse'), kind='signal_desk', initial_clock_ns=2000000000)
        d.act('InstallFacility', place=ref('bellhouse'), kind='clock_bench', initial_clock_ns=0)

        # 载入远山/外空提前发出的 300,000 km 慢波家书 (k=468‰ 红带，耗时 1.888 s)
        d.act('SeedSignal', place=ref('bellhouse'), signal_id='letter1', sent_at_ns=0, dist_m=300000000, k_milli=468, band='红带', pattern='冬衣补好了')

        # 乘客一路移动到新地点，视角、记一笔、行程登记与物理设施全部无缝衔接
        d.act('std.spatial.Open', door=ref('sliding', 'edge'))
        for edge, dest in [('sliding', 'hall'), ('corridor', 'gallery'), ('west', 'platform'), ('ridge_shuttle', 'garden_stop')]:
            d.move(a, edge, dest)
        d.act('RegisterDestination', passenger=a, destination='远山色灯工坊', contact_tomorrow='阿穗')
        assert d.read('PassengerStub', passenger=a) == [dict(destination='远山色灯工坊', contact_tomorrow='阿穗')]

        d.move(a, 'field_path', 'terrace')
        assert d.read('PassengerView', passenger=a)[0]['place'] == '敞天露台田'
        receipt, = d.act('ObserveCycle', passenger=a, setup='dark_sky')
        assert receipt['after'] == 26
        d.act('RecordNote', passenger=a, note_id='note_field', section='people', kind='archive', text='露台田挡光板拐角留着木匠斜缝')
        assert d.read('Journal', passenger=a)[0]['place'] == '敞天露台田'

        d.move(a, 'bell_lane', 'bellhouse')
        letter, = d.read('SignalReadings', passenger=a)
        assert (letter['arrival_ns'], letter['pattern'], letter['vg_milli']) == (1888247863, '冬衣补好了', 529)

        # 累计车队与相对论远航对表校验（含量程拒绝）
        d.act('DispatchRun', passenger=a, run_id='bad_run', speed_mps=0, round_s=10, seal='无效', reject=True)
        d.act('DispatchRun', passenger=a, run_id='fleet_100h', speed_mps=20, round_s=360000, seal='百小时')
        d.act('DispatchRun', passenger=a, run_id='rel_half_c', speed_mps=150000000, round_s=10, seal='半光速')
        d.act('DispatchRun', passenger=a, run_id='boundary', speed_mps=300001, round_s=1, seal='原分段边界')
        d.act('UnsealRun', passenger=a, run=ref('boundary'))
        d.act('UnsealRun', passenger=a, run=ref('fleet_100h'))
        d.act('UnsealRun', passenger=a, run=ref('rel_half_c'))
        slips = {r['seal']: r for r in d.read('RunLog', passenger=a)}
        assert slips['百小时']['delta_ps'] == 800
        assert slips['半光速']['delta_ps'] == 1180339887499
        assert slips['原分段边界']['delta_ps'] == 500003

        # 山脊风物志持久记录并支持更新
        d.act('RecordLore', entry_id='npc_sui', place=ref('terrace'), category='person', title='阿穗', summary='合住圃管田人，弥安旧识')
        d.act('RecordLore', entry_id='relic_note', place=ref('ward'), category='message', title='门后纸条', summary='留给下一批雨夜来客')
        d.act('UpdateLore', entry=ref('npc_sui'), summary='合住圃管田人，教大家辨认发光菜叶')
        lore = d.read('WorldLore', ward=w)
        assert len(lore) == 2
        assert any(r['title'] == '阿穗' and '辨认发光菜叶' in r['summary'] for r in lore)
        assert any(r['title'] == '门后纸条' and r['place'] == '值班宿房' for r in lore)


def test_signature_ribbons_and_conditional_order():
    with ephemeral_server() as server:
        d = Desk(server, 'signature', 'council')
        file = ref('council')
        d.act('OpenSession', author=True, docket=file)
        assert len(d.read('ReceivedSignals', docket=file, include_older_tapes=False)) == 2
        assert [r['year'] for r in d.read('ReceivedSignals', docket=file, include_older_tapes=True)] == [9, 10, 11, 13, 13]
        d.act('SealPrediction', docket=file, original_text='猜错了也保留')
        d.act('SealPrediction', docket=file, original_text='改答案', reject=True)
        assert not d.read('OpenLetter', docket=file)
        for place, age in [('近圃', 11), ('远圃', 15)]:
            assert d.read('PreviewSealAuthority', location=place, sealing_year=7) == [dict(ship_clock_year=age, authorized=True)]
        assert not d.read('PreviewSealAuthority', location='近圃', sealing_year=8)[0]['authorized']
        for route, seats, time, ship in [('接回', 24, 37, 27), ('直送', 0, 37, 27), ('接人送镜', 24, 38, 28)]:
            plan, = d.read('RouteProjection', route=route, passengers_taken_aboard=seats, delay_half_years=0, near_farm_extra_wait_half_years=0)
            assert (plan['completion_port_half_years'], plan['onboard_half_years']) == (time, ship)
        assert plan['far_farm_places_left'] == 0 and plan['far_farm_status'] == '可无缝交替'
        late, = d.read('RouteProjection', route='接人送镜', passengers_taken_aboard=23, delay_half_years=1, near_farm_extra_wait_half_years=0)
        wait, = d.read('RouteProjection', route='接人送镜', passengers_taken_aboard=23, delay_half_years=0, near_farm_extra_wait_half_years=1)
        assert late['far_farm_status'] == wait['far_farm_status'] == '错过交替'
        assert (late['remaining_ship_life_half_years'], wait['remaining_ship_life_half_years']) == (0, -1)
        assert not d.read('RouteProjection', route='直送', passengers_taken_aboard=1, delay_half_years=0, near_farm_extra_wait_half_years=0)
        d.act('IssueOrder', docket=file, first_stop='近圃', carries_mirror=True, delay_half_years=0, if_refused='留下客粮', ruling='两印有效')
        assert not d.read('ShipboardRecord', docket=file)
        log = dict(docket=file, route='接人送镜', passengers_taken_aboard=23, participant_statement='我留下')
        d.act('WriteLog', **log, near_farm_extra_wait_half_years=1, rations_left_person_half_years=13, reject=True)
        d.act('WriteLog', **log, near_farm_extra_wait_half_years=0, rations_left_person_half_years=14, reject=True)
        d.act('WriteLog', **log, near_farm_extra_wait_half_years=0, rations_left_person_half_years=13)
        assert d.read('ShipboardRecord', docket=file)[0]['passengers_taken_aboard'] == 23
        assert d.read('ShipboardCopy', docket=file)[0]['if_refused'] == '留下客粮'
        d.act('TurnToBackCover', docket=file)
        assert d.read('ReceivedSignals', docket=file, include_older_tapes=False) == [dict(year=19, color='红', command='驻', tooth_pattern=86)]
        assert d.read('OpenLetter', docket=file) == [dict(original_prediction='猜错了也保留')]
