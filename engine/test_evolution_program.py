"""In-memory contract tests for story.graph/1. No engine services or saves."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import meanwhile_native
from runtime import evolution as ep, programs as kernel_programs


CLOCK = 'demo.Dream'
OTHER = 'demo.Real'


def node(kind='demo.Cell', **properties):
    return {'type': kind, 'properties': properties}


def edge(source, target, kind='demo.Link', **properties):
    return {'source': 'node:'+source, 'target': 'node:'+target, 'type': kind, 'properties': properties}


def graph(**nodes):
    return {'nodes': nodes, 'edges': {}}


def rule(kind='demo.Cell', alias='x', **data):
    return {'ir': 'story.graph/1', 'select': {alias: kind}, **data}


def tick(**data):
    return rule(**{'clock': CLOCK, 'trigger': 'tick', **data})


def change(value, op='set', key='n', **kwargs):
    return {'field': 'x.'+key, 'value': value, 'op': op, **kwargs}


def flow(rate, key='n', **kwargs):
    return {'field': 'x.'+key, 'op': 'linear', 'rate': rate, **kwargs}


def get(path):
    return {'get': path}


def op(name, *args):
    return {'op': name, 'args': list(args)}


def runtime(g, **programs):
    return {'programs': {'demo.'+k: v for k, v in programs.items()}, 'bindings': {},
            'times': {CLOCK: 0, OTHER: 100}, 'seed': 42, 'owners': dict.fromkeys(g['nodes'], CLOCK)}


def props(g, key='a'):
    return g['nodes'][key]['properties']


class GraphProgramTest(unittest.TestCase):
    def test_kernel_dispatch_lowering_and_private_scope(self):
        g = graph(a=node(n=3, opaque={'decimal': 1.25}), b=node(n=5))
        rt = runtime(g, Add=tick(when=op('le', get('x.n'), 3), changes=[change(2, 'add')]))
        rt['owners']['b'] = OTHER
        with patch.object(kernel_programs, 'execute', wraps=kernel_programs.execute) as dispatch, \
                patch.object(meanwhile_native, 'evolution', wraps=meanwhile_native.evolution) as native:
            ep.advance(rt, g, CLOCK, 4)
        dispatch.assert_called_once()
        self.assertEqual(dispatch.call_args.args[3]['op'], 'evolution')
        native.assert_called_once()
        self.assertEqual(json.loads(native.call_args.args[0])['rules'][0]['guard'][1]['op'], 'lte')
        self.assertEqual(props(g), {'n': 5, 'opaque': {'decimal': 1.25}})
        self.assertEqual(props(g, 'b')['n'], 5)
        self.assertEqual(rt['times'], {CLOCK: 4, OTHER: 100})
        self.assertFalse(rt.keys() & {'grants', 'authority', 'selections', 'metrics'})

    def test_revoke_during_program_cannot_publish(self):
        g = graph(a=node(n=3))
        rt = runtime(g, Burn=tick(evolution=flow(-1)))
        domain = ep.Domain(rt, CLOCK)
        before = deepcopy((rt, g))
        execute = kernel_programs.execute

        def revoke(*args):
            result = execute(*args)
            domain.authority.freeze(domain.sid)
            return result

        with patch.object(kernel_programs, 'execute', revoke), self.assertRaises(PermissionError):
            domain.settle(rt, g, until=2)
        self.assertEqual((rt, g), before)

    def test_existing_fraction_and_queued_event_roundtrip(self):
        g = graph(a=node(n=5))
        rt = runtime(g, Burn=tick(evolution=flow('-1/3')),
                     Hear=tick(trigger={'event': 'demo.Bell'}, emit='demo.Heard'))
        saved = '["demo.Burn","a",0,"n",-1]'
        rt['program_remainders'] = {CLOCK: {saved: [2, 3]}, OTHER: {'untouched': [1, 2]}}
        rt['program_pending'] = {CLOCK: [dict(id='old', source='node:a', type='demo.Bell', generation=0,
                                              clock=CLOCK, at=1)]}
        events = ep.advance(rt, g, CLOCK, 1)
        self.assertEqual(events[1]['parents'], ['old'])
        self.assertEqual(props(g)['n'], 4)
        self.assertNotIn('program_pending', rt)
        self.assertEqual(rt['program_remainders'], {OTHER: {'untouched': [1, 2]}})

    def test_design_providers_and_generation(self):
        g = graph(bell=node('matter.Body', baseMass=2), a=node('mind.Subject'), b=node('mind.Subject'))
        slot = 'matter.effectiveMass'
        n = {'op': 'count_distinct', 'from': 'body', 'incoming': 'attention.Observes', 'by': 'source'}
        classic = rule('matter.Body', 'body', derive={slot: get('body.baseMass')})
        attention = rule('matter.Body', 'body', let={'n': n}, derive={
            slot: op('mul', get('body.baseMass'), op('add', 1, get('n')))})
        programs = {'attention.Weight': attention, 'classic.Weight': classic}

        def check(mass):
            before = deepcopy((g, programs))
            for name, expected in [('classic.Weight', 2), ('attention.Weight', mass)]:
                ep.validate(programs, {slot: name}, g)
                self.assertEqual(ep.derive(programs, {slot: name}, g), {'bell': {slot: expected}})
            self.assertEqual((g, programs), before)

        check(2)
        g['edges']['first'] = edge('a', 'bell', 'attention.Observes')
        g['edges']['second'] = edge('a', 'bell', 'attention.Observes')
        check(4)
        g['edges']['third'] = edge('b', 'bell', 'attention.Observes')
        check(6)
        g['edges']['third']['enabled'] = False
        check(4)
        g['edges']['third'].update(enabled=True, source_generation=0)
        g['nodes']['b']['generation'] = 1
        check(4)
        del g['edges']['third']
        check(4)

    def test_aggregation_projection_and_topology(self):
        g = graph(a=node(), b=node('demo.End', v=3), c=node('demo.End', v=5))
        g['edges'] = {'p': edge('a', 'b', rate=2), 'q': edge('a', 'c', rate=1)}
        q = {'from': 'x', 'outgoing': 'demo.Link'}
        outputs = {'s.total': dict(q, op='sum', value=op('mul', get('edge.rate'), get('target.s.double'))),
                   's.min': dict(q, op='min', field='target.v', empty=-1),
                   's.max': dict(q, op='max', field='target.v', empty=-2, where=op('lt', get('target.v'), 4)),
                   's.result': op('if', dict(q, op='not_exists'), 99, get('s.total'))}
        programs = {'s.A': rule(derive=outputs), 's.Z': rule('demo.End', derive={'s.double': op('mul', 2, get('x.v'))})}
        bindings = dict.fromkeys(outputs, 's.A') | {'s.double': 's.Z'}
        self.assertEqual(ep.derive(programs, bindings, g)['a'], {'s.total': 22, 's.min': 3, 's.max': 3, 's.result': 22})
        g['edges'].clear()
        self.assertEqual(ep.derive(programs, bindings, g)['a'], {'s.total': 0, 's.min': -1, 's.max': -2, 's.result': 99})

    def test_static_checks_without_matches(self):
        g = graph()
        invalid = [get('s.v'), get('missing.var'), op('div', 1, 2), op('add', True, 1), 1.25,
                   {'op': 'min', 'from': 'x', 'incoming': 's.Link', 'field': 'source.n'},
                   {'op': 'not_exists', 'from': 'missing', 'incoming': 's.Link'},
                   {'op': 'not_exists', 'from': 'x', 'incoming': 's.Link', 'depth': '*'}]
        for expr in invalid:
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                ep.validate({'s.P': rule(derive={'s.v': expr})}, {'s.v': 's.P'}, g)
        for binding in ({}, {'s.v': 's.Wrong'}):
            with self.assertRaises(ValueError):
                ep.validate({'s.P': rule(derive={'s.v': 2})}, binding, g)
        with self.assertRaises(ValueError):
            ep.validate({'s.P': rule(let={'i': get('j'), 'j': get('i')}, derive={'s.v': get('i')})}, {'s.v': 's.P'}, g)
        with self.assertRaises(ValueError):
            ep.validate({'s.P': tick(evolution=flow({'p': 1, 'q': 0}))}, {}, g)
        with self.assertRaises(ValueError):
            ep.validate({'s.P': tick(trigger={'event': 's.Loop'}, emit='s.Loop')}, {}, g)

    def test_units_and_protected_fields(self):
        g = graph(a=node(n=3, k=4))
        g['node_types'] = {'demo.Cell': {'fields': {'n': {'unit': 'kg'}, 'k': {'unit': 'm', 'managed': True}}}}
        for item in (change(get('x.k')), change(3, key='k')):
            with self.assertRaises(ValueError):
                ep.validate({'s.P': tick(changes=[item])}, {}, g)
        with self.assertRaises(ValueError):
            ep.validate({'s.P': rule(derive={'s.v': op('le', get('x.k'), get('x.n'))})}, {'s.v': 's.P'}, g)
        g['node_types']['demo.Cell']['fields']['n']['audience'] = 'hidden'
        with self.assertRaises(ValueError):
            ep.validate({'s.P': rule(derive={'s.v': get('x.n')})}, {'s.v': 's.P'}, g)

    def test_scoped_writes_and_reads(self):
        g = graph(a=node(n=1), b=node(n=5), c=node(n=7))
        g['edges'] = {'x': edge('b', 'a'), 'y': edge('c', 'a')}
        count = {'op': 'count_distinct', 'from': 'x', 'incoming': 'demo.Link', 'by': 'source'}
        rt = runtime(g, A=tick(changes=[change(op('add', get('demo.count'), 2), 'add')]),
                     B=tick(clock=OTHER, evolution=flow(-1)), C=rule(derive={'demo.count': count}))
        rt['bindings'] = {'demo.count': 'demo.C'}
        rt['owners']['b'] = OTHER
        del rt['owners']['c']
        ep.advance(rt, g, CLOCK, 3)
        self.assertEqual([props(g, k)['n'] for k in 'abc'], [7, 5, 7])
        self.assertEqual(rt['times'], {CLOCK: 3, OTHER: 100})
        ep.advance(rt, g, OTHER, 102)
        self.assertEqual([props(g, k)['n'] for k in 'abc'], [7, 3, 7])

    def test_merge_and_snapshot_order(self):
        for strategy, operation, initial, a, b, expected in [
                ('sum', 'add', 10, -3, 1, 8), ('multiply', 'multiply', 10, 3, 2, 60),
                ('min', 'set', 1, 4, 5, 4), ('max', 'set', 20, 4, 5, 5),
                ('union', 'union', ['old'], ['z', 'x'], ['x'], ['x', 'z'])]:
            for reverse in (False, True):
                with self.subTest(strategy=strategy, reverse=reverse):
                    g = graph(a=node(n=initial, prior=initial))
                    rt = runtime(g, A=tick(merge={'x.n': strategy}, changes=[change(a, operation)]),
                                 B=tick(changes=[change(b, operation), change(get('x.n'), key='prior')]))
                    if reverse:
                        rt['programs'] = dict(reversed(rt['programs'].items()))
                    ep.advance(rt, g, CLOCK, 1)
                    self.assertEqual(props(g), {'n': expected, 'prior': initial})

    def test_priority_and_rejected_writes(self):
        g = graph(a=node(n=10))
        a = tick(changes=[change(4, priority=1)], emit='s.Lost', merge={'x.n': 'priority'})
        b = tick(changes=[change(8, priority=2)], emit='s.Won')
        rt = runtime(g, A=a, B=b)
        self.assertEqual([e['type'] for e in ep.advance(rt, g, CLOCK, 1)], ['s.Won'])
        self.assertEqual(props(g)['n'], 8)
        b['changes'][0]['priority'] = 1
        for policy in ('priority', 'exclusive', 'sum'):
            a['merge']['x.n'] = policy
            before = deepcopy((rt, g))
            with self.assertRaises(ValueError):
                ep.advance(rt, g, CLOCK, 2)
            self.assertEqual((rt, g), before)

    def test_candle_causal_order_decision_and_reference(self):
        g = graph(a=node('candle.Candle', fuel=100), b=node(lit=True, reading=True, count=0))
        candle = tick(kind='candle.Candle', alias='candle', evolution={'field': 'candle.fuel', 'op': 'linear',
                      'rate': -1, 'minimum': 0}, thresholds=[{'crosses_down': 0, 'emit': 'candle.Extinguished'}])
        rt = runtime(g, Z=candle, Y=tick(trigger={'event': 'candle.Extinguished'}, changes={'x.lit': False},
                     emit={'type': 'demo.Dark', 'decision': True, 'reason': 'Pause'}),
                     A=tick(trigger='event', event='demo.Dark', changes={'x.reading': False}, emit='demo.Done'),
                     B=tick(trigger={'event': 'demo.Done'}, changes=[change(1, 'add', 'count')]))
        ref, copy = deepcopy((rt, g))
        events = ep.advance(rt, g, CLOCK, 10000)
        self.assertEqual(ep.advance(ref, copy, CLOCK, 10000, reference=True), events)
        self.assertEqual((rt, g), (ref, copy))
        self.assertEqual(rt['times'][CLOCK], 100)
        self.assertEqual([(e['at'], e['type']) for e in events],
                         [(100, 'candle.Extinguished'), (100, 'demo.Dark'), (100, 'demo.Done')])
        self.assertEqual(events[1]['parents'], [events[0]['id']])
        self.assertEqual(events[2]['parents'], [events[1]['id']])
        self.assertEqual(props(g, 'b'), {'lit': False, 'reading': False, 'count': 1})
        self.assertEqual(ep.advance(rt, g, CLOCK, 1000000), [])
        self.assertEqual(props(g)['fuel'], 0)

    def test_distinct_equal_events_and_delayed_delivery(self):
        g = graph(a=node(n=1, k=0))
        rt = runtime(g, Z=tick(evolution=flow(-1, minimum=0), thresholds=[
            {'crosses_down': 0, 'emit': 'demo.Bell', 'after': 2}, {'crosses_down': 0, 'emit': 'demo.Bell', 'after': 2}]),
            A=tick(trigger={'event': 'demo.Bell'}, changes=[change(1, 'add', 'k')], merge={'x.k': 'sum'},
                   emit={'type': 'demo.Heard', 'decision': True}))
        self.assertEqual(ep.advance(rt, g, CLOCK, 2), [])
        rt = json.loads(json.dumps(rt))
        events = ep.advance(rt, g, CLOCK, 999)
        self.assertEqual(rt['times'][CLOCK], 3)
        self.assertEqual(props(g)['k'], 2)
        self.assertEqual([e['type'] for e in events], ['demo.Bell']*2 + ['demo.Heard']*2)
        self.assertEqual(len({e['id'] for e in events}), 4)
        self.assertEqual([e['parents'][0] for e in events[2:]], [e['id'] for e in events[:2]])

    def test_changed_batch_and_negative_anchor(self):
        g = graph(a=node(lit=True), p=node('demo.Person', present=True), q=node('demo.Person', present=False))
        g['edges'] = {'p': edge('p', 'a'), 'q': edge('q', 'a')}
        empty = {'op': 'not_exists', 'from': 'x', 'incoming': 'demo.Link', 'where': get('source.present')}
        rt = runtime(g, Swap=tick(kind='demo.Person', changes={'x.present': op('not', get('x.present'))}),
                     Off=tick(trigger={'changed': empty}, transition='rises', changes={'x.lit': False}, emit='s.Off'),
                     Log=tick(trigger='changed', changed='x.lit', emit='s.Change'))
        self.assertEqual(ep.advance(rt, g, CLOCK, 1), [])  # one out and one in
        del rt['programs']['demo.Swap']
        del g['edges']['q']
        self.assertEqual([e['type'] for e in ep.advance(rt, g, CLOCK, 3)], ['s.Off', 's.Change'])
        g['edges']['q'] = edge('q', 'a')
        self.assertEqual(ep.advance(rt, g, CLOCK, 4), [])
        g['edges']['q']['enabled'] = False
        self.assertEqual([e['type'] for e in ep.advance(rt, g, CLOCK, 5)], ['s.Off'])
        with self.assertRaises(ValueError):
            ep.advance(rt, g | {'complete': False}, CLOCK, 6)

    def test_feedback_rolls_back_entire_request(self):
        g = graph(a=node(n=5, on=False))
        rt = runtime(g, T=tick(evolution=flow(-1), thresholds=[{'crosses_down': 0, 'emit': 's.On'}]),
                     A=tick(trigger={'event': 's.On'}, changes={'x.on': True}),
                     B=tick(trigger={'changed': 'x.on'}, changes={'x.on': op('not', get('x.on'))}))
        start = deepcopy((rt, g))
        with self.assertRaisesRegex(ValueError, 'oscillation'):
            ep.advance(rt, g, CLOCK, 1000)
        self.assertEqual((rt, g), start)
        ep.advance(rt, g, CLOCK, 4)
        self.assertEqual(props(g)['n'], 1)

    def test_finite_changed_chain_and_noop(self):
        g = graph(a=node(n=0))
        rt = runtime(g, Start=tick(when=op('eq', get('x.n'), 0), changes={'x.n': 1}),
                     Step=tick(trigger={'changed': 'x.n'}, changes={'x.n': op('min', 4, op('add', get('x.n'), 1))},
                               emit='demo.Updated'))
        events = ep.advance(rt, g, CLOCK, 2)
        self.assertEqual([e['at'] for e in events], [1]*4)
        self.assertEqual(len({e['id'] for e in events}), 4)
        self.assertEqual(props(g)['n'], 4)

    def test_quiet_prefix_does_not_require_unobserved_outputs(self):
        g = graph(a=node(n=-ep.LIMIT))
        rt = runtime(g, T=tick(evolution=flow(ep.LIMIT)),
                     Slot=rule(derive={'demo.double': op('mul', get('x.n'), 2)}))
        rt['bindings'] = {'demo.double': 'demo.Slot'}
        ref, copy = deepcopy((rt, g))
        for state, data, reference in [(rt, g, False), (ref, copy, True)]:
            self.assertEqual(ep.advance(state, data, CLOCK, 2, reference=reference), [])
            self.assertEqual(props(data)['n'], ep.LIMIT)
            with self.assertRaisesRegex(ValueError, 'overflow'):
                ep.derive(state['programs'], state['bindings'], data)
        self.assertEqual((rt, g), (ref, copy))

    def test_change_log_prevents_skipping_and_empty_world_skips(self):
        g = graph(a=node(n=5))
        rt = runtime(g, Burn=tick(evolution=flow(-1, minimum=0)),
                     Watch=tick(trigger='changed', changed='x.n', emit='demo.Log'))
        self.assertEqual([e['at'] for e in ep.advance(rt, g, CLOCK, 8)], [1, 2, 3, 4, 5])
        with patch.object(ep, 'MAX_WORK', 20):
            empty = runtime(g)
            ep.advance(empty, g, CLOCK, 1000000)
            self.assertEqual(empty['times'][CLOCK], 1000000)
            with self.assertRaisesRegex(ValueError, 'budget'):
                ep.advance(runtime(g), g, CLOCK, 1000000, reference=True)

    def test_exact_remainder_split_and_reload(self):
        g = graph(a=node(n=2))
        rt = runtime(g, T=tick(evolution=flow({'p': -2, 'q': 200}, minimum=0),
                               thresholds=[{'crosses_down': 1, 'emit': 'demo.Low'}]))
        ref, copy = deepcopy((rt, g))
        events = ep.advance(ref, copy, CLOCK, 100, reference=True)
        self.assertEqual(ep.advance(rt, g, CLOCK, 99), [])
        self.assertEqual(props(g)['n'], 2)
        rt = json.loads(json.dumps(rt))
        self.assertEqual(ep.advance(rt, g, CLOCK, 100), events)
        self.assertEqual((rt, g), (ref, copy))
        self.assertEqual(props(g)['n'], 1)
        self.assertEqual(events[0]['at'], 100)

    def test_rate_conversion_and_generation(self):
        g = graph(a=node(n=0))
        rt = runtime(g, T=tick(evolution=flow('1/2')))
        ep.advance(rt, g, CLOCK, 1)
        evolution = rt['programs']['demo.T']['evolution']
        evolution['rate'] = '1/3'
        with self.assertRaisesRegex(ValueError, 'inexact'):
            ep.advance(rt, g, CLOCK, 2)
        evolution['rate'] = '1/4'
        ep.advance(rt, g, CLOCK, 3)
        self.assertEqual(props(g)['n'], 1)
        ep.advance(rt, g, CLOCK, 6)
        g['nodes']['a']['generation'] = 1
        ep.advance(rt, g, CLOCK, 7)
        self.assertEqual(props(g)['n'], 1)

    def test_segmented_growth_and_early_interrupt(self):
        g = graph(a=node(n=0, rain=False))
        rt = runtime(g, T=tick(evolution=flow(op('if', get('x.rain'), 3, 1)),
                               thresholds=[{'crosses_up': 400, 'emit': 's.Ready'}]))
        events = []
        for end, rain in [(100, False), (300, True), (500, False)]:
            props(g)['rain'] = rain
            events.extend(ep.advance(rt, g, CLOCK, end))
        self.assertEqual(props(g)['n'], 900)
        self.assertEqual([e['at'] for e in events], [200])
        rt['programs']['demo.T'] = tick(evolution=flow(2), thresholds=[
            {'crosses_up': i, 'emit': 's.Stop', 'decision': True} for i in (913, 905)])
        self.assertEqual(ep.advance(rt, g, CLOCK, 1000000)[0]['at'], 503)
        self.assertEqual(props(g)['n'], 906)

    def test_hard_limits_and_noop(self):
        g = graph(a=node(n=ep.LIMIT-1))
        rt = runtime(g, T=tick(evolution=flow(1)))
        start = deepcopy((rt, g))
        for until in (-1, True, 0.5, 2, ep.LIMIT+1):
            with self.subTest(until=until), self.assertRaises(ValueError):
                ep.advance(rt, g, CLOCK, until)
            self.assertEqual((rt, g), start)
        self.assertEqual(ep.advance(rt, g, CLOCK, 0), [])
        rt = runtime(g, T=tick(emit='s.A'))
        start = deepcopy((rt, g))
        for limit in ('MAX_EVENTS', 'MAX_WORK'):
            with patch.object(ep, limit, 5), self.assertRaisesRegex(ValueError, 'budget'):
                ep.advance(rt, g, CLOCK, 20)
            self.assertEqual((rt, g), start)
        ep.advance(runtime(g), g, CLOCK, 1000000)


if __name__ == '__main__':
    unittest.main()
