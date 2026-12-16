"""In-memory compiler/native execution boundary and persisted identity fixtures."""

import json
import unittest
from unittest.mock import patch

import meanwhile_native
from runtime import evolution as ep
from test_evolution_program import CLOCK, change, flow, get, graph, node, op, rule, runtime, tick


class NativeEvolutionTest(unittest.TestCase):
    def test_single_native_dispatch_and_literal_sets(self):
        literal = ['read', 'x', 'n']
        g = graph(a=node(n=3, tags=[]))
        rt = runtime(g, Add=tick(when=op('le', get('x.n'), 3),
                                 changes=[change(2, 'add'), change(literal, key='tags')]))
        with patch.object(meanwhile_native, 'evolution', wraps=meanwhile_native.evolution) as native:
            ep.advance(rt, g, CLOCK, 4)
        native.assert_called_once()
        self.assertEqual(json.loads(native.call_args.args[0])['rules'][0]['guard'][1]['op'], 'lte')
        self.assertEqual(g['nodes']['a']['properties'], {'n': 5, 'tags': literal})
        programs = {'s.P': rule(derive={'s.v': op('eq', get('x.tags'), literal)})}
        self.assertEqual(ep.derive(programs, {'s.v': 's.P'}, g), {'a': {'s.v': True}})

    def test_saved_python_event_ids(self):
        key = '\u706f\U0001f433'
        g = graph(**{key: dict(node(n=4), generation='\u7532')})
        rt = runtime(g, Flow=tick(evolution=flow('-2/3', minimum=0), thresholds=[
            {'crosses_down': 2, 'emit': 's.Fire', 'after': 2}]),
            Watch=tick(trigger={'changed': 'x.n'}, emit='s.Changed'),
            Stop=tick(trigger={'event': 's.Fire'}, emit={'type': 's.Stop', 'decision': True}))
        events = ep.advance(rt, g, CLOCK, 100)
        self.assertEqual(rt['times'][CLOCK], 5)
        self.assertEqual(rt['program_remainders'][CLOCK], {
            r'["demo.Flow","\u706f\ud83d\udc33","\u7532","n",-1]': [1, 3]})
        self.assertEqual([e['id'] for e in events], [
            'f417215c3460aa89671127ffe315517c6c7aa6182cfc5994b735174a23e37c18',
            '15af03199acddb80edb3bf331be15cb65d5e9875b846795861c542d6a7d916fa',
            'f3f1e4dfb9417901f38979621735a359dd13531808fb377d66a51bc6f1711168',
            '4fec3ce2873f7754f43ab18e86d51926d68a3aba366f6077d7b53d5546b16159',
            '1d459263440d9d144a7dcd4e0516d6cedd79a38c51808517745bae28f2088ab1'])
