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
        first, = d.read('SignalReadings', passenger=a)
        assert (first['violet'], first['green'], first['red']) == (156, -1, -1)
        d.act('EmitSignal', passenger=a, signal_id='blind', distance=9, pattern='自选')
        assert d.read('SignalReadings', passenger=a)[1]['pattern'] == ''
        d.act('WaitUntil', passenger=a, sixth_tick=174)
        old, new = d.read('SignalReadings', passenger=a)
        assert (old['green'], old['red'], new['violet'], new['green'], new['pattern']) == (174, -1, 174, -1, '自选')
        d.act('WaitUntil', passenger=a, sixth_tick=173, reject=True)
        d.act('WaitUntil', passenger=a, sixth_tick=228)
        old, new = d.read('SignalReadings', passenger=a)
        assert (old['red'], new['green'], new['red']) == (228, 183, 210)
        d.move(a, 'overlook', 'platform')
        d.move(a, 'inspection', 'yard')
        d.act('DispatchRun', passenger=a, run_id='car', station_leg=8, distance=6, seal='一角折起')
        assert d.read('RunLog', passenger=a)[0]['round_vehicle'] == -1
        d.act('UnsealRun', passenger=b, run=ref('car'), reject=True)
        d.act('UnsealRun', passenger=a, run=ref('car'))
        slip, = d.read('RunLog', passenger=a)
        assert (slip['round_station'], slip['round_vehicle']) == (16, 20)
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
        d.act('InstallFacility', place=ref('terrace'), kind='seed_tray', initial_sixth_tick=0)
        d.act('InstallFacility', place=ref('terrace'), kind='seed_tray', initial_sixth_tick=0, reject=True)
        d.act('InstallFacility', place=ref('bellhouse'), kind='signal_desk', initial_sixth_tick=300)
        d.act('InstallFacility', place=ref('bellhouse'), kind='repair_yard', initial_sixth_tick=0)

        # 载入远山提前发出的紫红家书
        d.act('SeedSignal', place=ref('bellhouse'), signal_id='letter1', sent_at=120, distance=30, pattern='冬衣补好了')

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
        assert (letter['violet'], letter['green'], letter['red'], letter['pattern']) == (180, 210, 300, '冬衣补好了')

        # 长途勾股标定 (15, 20) -> 斜边 25（往返站钟 30，往返车钟 50）
        d.act('DispatchRun', passenger=a, run_id='bad_run', station_leg=5, distance=5, seal='无效', reject=True)
        d.act('DispatchRun', passenger=a, run_id='long_run', station_leg=15, distance=20, seal='红蜡')
        d.act('UnsealRun', passenger=a, run=ref('long_run'))
        slip, = d.read('RunLog', passenger=a)
        assert (slip['round_station'], slip['round_vehicle']) == (30, 50)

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
