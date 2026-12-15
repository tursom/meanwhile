import unittest

from runtime.lifecycle import deadline, first_due, protected


class RuntimeLifecycleTest(unittest.TestCase):
    def test_deadlines_are_inclusive_and_ordered_not_comparable_across_axes(self):
        end = deadline(100, 4)
        self.assertIsNone(first_due(('a', 103, end), ('b', 999, deadline(0, None))))
        self.assertEqual(first_due(('a', 104, end), ('b', 10, 1)), 'a')
        self.assertEqual(first_due(('a', 103, end), ('b', 10, 1)), 'b')

    def test_conditional_sources_cannot_bootstrap_their_own_cycle(self):
        candidates = {'a', 'b', 'c', 'd'}
        links = {'root': {'a'}, 'bridge': {'c'}, 'c': {'b'}}
        gates = {'bridge': {'a', 'b'}, 'd': {'a', 'c'}}
        self.assertEqual(protected(candidates, {'root'}, links, gates), {'a'})
        self.assertEqual(protected(candidates, {'root', 'b'}, links, gates), candidates)
        # A second pass can shrink the candidate set without rebuilding gates.
        self.assertEqual(protected(candidates - {'b'}, {'root'}, links, gates), {'a', 'c', 'd'})
        self.assertEqual(protected(candidates, set(), links, gates), set())
