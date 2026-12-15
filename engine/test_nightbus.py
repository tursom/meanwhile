import json
import math
import sqlite3
import unittest
from decimal import Decimal
from pathlib import Path

import creation
import scenes
import setting
import state
import story
import timeline
import views


def turn(**fields):
    return dict(input='调查', narration='周围很安静。', minutes=1, **fields)


def walk(*rooms):
    return turn(routes={'passenger': list(rooms)}, changes={'passages': {'sliding': {'door': 'open'}}})


def measure(action, room, **params):
    roles = {'actor': 'character:passenger', 'room': 'scene:' + room}
    return turn(actions=[dict(id='read', type='world.' + action, roles=roles, params=params)])


def exposure(incoming, outgoing):
    return measure('Expose', 'nursery', incoming=incoming, outgoing=outgoing)


def reading(start, action, **params):
    draft = turn(actions=[dict(id='read', type='world.' + action, roles={'actor': 'character:passenger'}, params=params)])
    outcome, = state.advance(start, draft)['turn']['outcomes']
    return {key: Decimal(value) for key, value in outcome['captured'].items()}


class NightBusTest(unittest.TestCase):
    def setUp(self):
        self.root = state.initial(story_id='automatic-door', seed=1)

    def test_public_opening_and_private_passenger_card(self):
        config = setting.story('automatic-door')
        form = creation.questionnaire(config, config.default_start)
        self.assertEqual(list(form['types']), ['name', 'familiar', 'promise', 'gesture'])
        answers = dict(name='小梁', familiar=['修理门窗'], promise='替朋友还书', gesture='敲两下表盘')
        start = state.initial(story_id='automatic-door', answers=answers)
        player = start['characters']['passenger']
        self.assertEqual(player['skills'], answers['familiar'])
        self.assertEqual(player['profile']['identity']['name'], answers['name'])
        for key in ('promise', 'gesture'):
            self.assertEqual(player['extensions'][key]['value'], answers[key])
        opening = scenes.view(start, 'passenger')
        self.assertEqual(set(opening['people']), {'passenger', 'attendant'})
        self.assertEqual(opening['exits']['hall']['door'], 'closed')
        self.assertFalse(player['inventory'])
        self.assertTrue({'soup_a', 'soup_b'} <= opening['items'].keys())
        public = json.dumps([config.name, setting.world(config.world).name, config.default_start, form,
                             opening, views.render(start), scenes.view(start, 'attendant')], ensure_ascii=False)
        for secret in ('正交', '宇宙', '穿越', '旧屋', '陈泊', '合住圃', answers['promise'], answers['gesture']):
            self.assertNotIn(secret, public)

    def test_hands_and_independent_notes_survive_reload_and_fork(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, self.root)
        holding = dict(inventory=['soup_a', 'soup_b'], hands={'left': 'soup_a', 'right': 'soup_b'})
        node = timeline.play(db, turn(changes={'characters': {'passenger': holding}}))
        draft = walk('hall')
        observation = '握柄未松，能按约定节拍勾环；只直述这个触点。'
        draft['components'] = {'character:passenger': {'world.Notebook': {'body': observation}}}
        saved = timeline.load(db, timeline.play(db, draft))
        self.assertEqual(saved['characters']['passenger']['hands'], holding['hands'])
        self.assertEqual(saved['components']['character:passenger']['world.Notebook']['body'], observation)
        self.assertEqual(saved['components']['character:rider']['world.Notebook']['body'], '未记录')
        self.assertNotIn(observation, views.render(saved))
        timeline.mark(db, '沿管廊', node, branch=True)
        direct = timeline.load(db, timeline.play(db, walk('hall', 'gallery', 'platform')))
        self.assertIn('driver', scenes.view(direct, 'passenger')['people'])
        self.assertEqual(direct['components']['character:passenger']['world.Notebook']['body'], '未记录')
        self.assertIn('接收簿', ''.join(story.native_material(direct, '')[-1]))

    def test_tray_requires_local_observer_and_accumulates(self):
        with self.assertRaises(ValueError):
            state.advance(self.root, exposure(0, 18))
        here = state.advance(self.root, walk('hall', 'nursery'))
        for cycle, (incoming, outgoing, stock) in enumerate([(21, 8, 18), (15, 16, 18), (0, 18, 24), (3, 15, 28)], 1):
            here = state.advance(here, exposure(incoming, outgoing))
            self.assertEqual(here['components']['scene:nursery']['world.Tray'], dict(cycles=cycle, stock=stock))

    def test_depleted_tray_cannot_go_negative(self):
        here = state.advance(self.root, walk('hall', 'nursery'))
        here = state.advance(here, exposure(132, 0))
        self.assertEqual(here['components']['scene:nursery']['world.Tray'], dict(cycles=1, stock=0))

    def test_pulse_delays_and_route_to_yard(self):
        here = state.advance(self.root, walk('hall', 'nursery', 'skylight'))
        for distance, delays in [(6, (2, 3, 6)), (12, (4, 6, 12)), (18, (6, 9, 18)), (9, (3, 4.5, 9))]:
            here = state.advance(here, measure('Pulse', 'skylight', distance=distance))
            receiver = here['components']['scene:skylight']['world.Receiver']
            self.assertEqual(tuple(receiver[k] / 6 for k in ('violet', 'green', 'red')), delays)
        yard = state.advance(here, turn(routes={'passenger': ['platform', 'yard']}))
        self.assertIn('receipt', scenes.view(yard, 'passenger')['items'])
        self.assertIn('空车验收单', ''.join(story.native_material(yard, '')[-1]))

    def test_clock_at_track_and_non_integral_legs_on_timeline(self):
        with self.assertRaises(ValueError):
            state.advance(self.root, measure('ClockRun', 'ward', duration='1', distance='1'))
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, self.root)
        node = timeline.play(db, walk('hall', 'gallery', 'platform', 'yard'))
        for i, (dt, dx) in enumerate([(4, 3), (12, 5), (8, 6), (1, 1), (2.5, 0)], 1):
            draft = measure('ClockRun', 'yard', duration=str(dt), distance=str(dx))
            preview = timeline.reader(db, node).preview(draft)
            node = timeline.play(db, draft)
            saved = timeline.load(db, node)
            self.assertEqual(saved['turn']['outcomes'], preview['turn']['outcomes'])
            self.assertEqual(saved['components']['scene:yard']['world.Track']['runs'], i)
            data = saved['turn']['outcomes'][0]['captured']
            self.assertEqual(float(data['station']), 2*dt)
            self.assertAlmostEqual(float(data['vehicle']), 2*math.hypot(dt, dx))

    def test_rotation_arc_and_four_momentum(self):
        s = self.root
        self.assertEqual(reading(s, 'Interval', dt='0', dx='3', dy='4', dz='0')['proper'], 5)
        f = reading(s, 'Frame', angle='1.2', dt='4', dx='3')
        self.assertAlmostEqual(math.hypot(f['time'], f['space']), 5)
        arc = reading(s, 'Accelerate', acceleration='1', proper='2')
        self.assertAlmostEqual(float(arc['dt']), math.sin(2))
        self.assertAlmostEqual(float(arc['dx']), 1-math.cos(2))
        self.assertLess(arc['ut'], 0)
        self.assertEqual(reading(s, 'Accelerate', acceleration='0', proper='4')['dt'], 4)
        p = reading(s, 'Momentum', mass='5', vx='0.75', vy='0', vz='0')
        self.assertEqual((p['energy'], p['px'], p['kinetic']), (4, 3, 1))
        pair = dict(energy='8', px='0', py='0', pz='0', m1='5', m2='5')
        out = reading(s, 'Collision', **pair)
        self.assertEqual((out['parallel1'], out['parallel2'], out['transverse']), (4, 4, 3))
        with self.assertRaises(ValueError):
            reading(s, 'Collision', **(pair | {'energy': '11'}))

    def test_orthogonal_clocks_can_meet_without_agreeing(self):
        lines = dict(dt='5', dx='-3', dy='0', dz='0', ut='1', ux='0', uy='0', uz='0',
                     vt='0', vx='1', vy='0', vz='0')
        hit = reading(self.root, 'Encounter', **lines)
        self.assertEqual((hit['time_a'], hit['time_b'], hit['future_hit']), (5, 3, 1))
        miss = reading(self.root, 'Encounter', **(lines | {'dy': '1'}))
        self.assertEqual((miss['miss'], miss['future_hit']), (1, 0))
        past = reading(self.root, 'Encounter', **(lines | {'dx': '3'}))
        self.assertEqual((past['time_b'], past['future_hit']), (-3, 0))

    def test_brief_preview_and_saved_measurement_are_narrator_only(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, self.root)
        args = story.command_parser().parse_args(['graph', 'preview', '--brief'])
        args.draft = turn(actions=[dict(id='ray', type='world.Wave', roles={'actor': 'character:passenger'},
                                        params=dict(wavelength='1.25', distance='12', emitted='20', observer='0'))])
        lines = []
        story.execute(db, Path('test.sqlite'), args, emit=lines.append)
        report = json.loads('\n'.join(lines))
        self.assertEqual(report['outcomes'][0]['captured']['arrival'], '29')
        self.assertEqual(timeline.active(db), ('main', 0, 0))
        saved = timeline.load(db, timeline.play(db, args.draft))
        self.assertEqual(saved['turn']['outcomes'], report['outcomes'])
        self.assertNotIn('29', views.render(saved))
        self.assertNotIn('world.Wave', views.render(saved))

    def test_continuous_spectrum_doppler_polarization_and_recoil(self):
        s = self.root
        wave = dict(wavelength='1.25', distance='12', emitted='20', observer='-0.75')
        light = reading(s, 'Wave', **wave)
        self.assertEqual((light['arrival'], light['observed_frequency']), (29, 0))
        self.assertEqual(reading(s, 'Wave', **(wave | {'wavelength': '1'}))['arrival'], 20)
        field = reading(s, 'Optics', kx='0.8', ky='0', kz='0', observer='-0.75', at='1', ax='0', ay='0', az='0')
        self.assertEqual(field['observed_time'], light['observed_time'])
        self.assertEqual(field['nu']*field['pt'] + light['kappa']*field['px'], 0)
        recoil = reading(s, 'Emit', mass='3', wavelength='1.25')
        self.assertEqual(recoil['remaining']+light['frequency'], 3)
        self.assertEqual(recoil['recoil']+light['kappa'], 0)
        absorbed = reading(s, 'Absorb', mass='3', wavelength='1.25')
        self.assertEqual(absorbed['energy']-light['frequency'], 3)
        self.assertEqual(absorbed['momentum'], light['kappa'])
        meet = reading(s, 'Intercept', wavelength='1.25', distance='12', velocity='1')
        self.assertEqual((meet['position'], meet['delay']), (48, 36))
        for wavelength in ('1.25', '1.5'):
            miss = reading(s, 'Intercept', wavelength=wavelength, distance='12', velocity='2')
            self.assertEqual((miss['arrives'], miss['delay']), (0, -1))
        matched = reading(s, 'Intercept', wavelength='1.25', distance='12', velocity='1.333333333333')
        self.assertEqual(matched['arrives'], 1)
        with self.assertRaises(ValueError):
            reading(s, 'Wave', **(wave | {'wavelength': '0.9'}))

    def test_thermal_and_field_limits(self):
        for speed, sign in [('0.5', -1), ('1', 0), ('2', 1)]:
            q = reading(self.root, 'Thermal', mass='2', speed=speed, other_beta='0')
            self.assertEqual(q['beta'].compare(0), sign)
            self.assertEqual(-q['beta'], q['entropy_gradient'])
        spectrum = reading(self.root, 'Cavity', frequency='0.5', beta='2')
        self.assertAlmostEqual(float(spectrum['occupation']), 1/math.expm1(1))
        for radius, factor in [('0.5', 2), ('1', -1)]:
            q = reading(self.root, 'Charge', charge='1', radius=radius)
            self.assertAlmostEqual(float(q['potential']), factor/(4*math.pi))
            self.assertAlmostEqual(float(q['field']), factor/(4*math.pi*float(radius)))

    def test_gravity_and_quantum_limits(self):
        s = self.root
        g = reading(s, 'Gravity', mass='3', radius='2', dt='5', dr='0', dphi='0', far_frequency='0.8')
        self.assertEqual((g['proper'], g['local_frequency']), (10, Decimal('0.4')))
        orbit = reading(s, 'Orbit', mass='3', radius='2', energy='1', angular='0', cosmological='0')
        self.assertAlmostEqual(float(orbit['radial_magnitude']), float(g['escape_speed']))
        wave = reading(s, 'MatterWave', mass='5', px='3', py='0', pz='0', x='0', y='0', z='0', time='0.0625')
        self.assertEqual((wave['frequency'], wave['imaginary']), (4, 1))
        levels = reading(s, 'Levels', mass='16', alpha='0.5', lower=1, upper=2)
        self.assertEqual(levels['gap'], Decimal('0.75'))
