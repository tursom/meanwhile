"""Boundary cases for the native clock and loaded-record adapters."""

from copy import deepcopy
import unittest

from domains import property_lifecycle
from state import advance, initial
from test_lifecycle import tea, turn


class NativeLifetimeTest(unittest.TestCase):
    def test_redeclare_at_deadline_then_touch_does_not_extend_temporary(self):
        start = advance(initial(seed=1), turn(changes={'items': {'tea': tea()}}))
        changed = advance(start, turn(7, changes={'items': {'tea': {
            'lifecycle': {'policy': 'temporary', 'turns': 2}}}}))
        stamp = changed['tracking']['stamps']['item:tea']
        self.assertEqual(stamp['created_turn'], changed['tracking']['turn'])
        self.assertEqual(stamp['created_minute'], changed['world']['elapsed_minutes'])
        touched = advance(changed, turn(touch=['item:tea']))
        self.assertNotIn('tea', advance(touched, turn(touch=['item:tea']))['items'])
        self.assertIn('tea', start['items'])

    def test_loaded_active_property_requires_a_strict_deadline(self):
        data = advance(initial(seed=1), turn(changes={'characters': {
            'anna': {'intimacy': {'willingness': 'willing'}}}}))
        for end in (None, True, 0):
            broken = deepcopy(data)
            record = broken['tracking']['expiry']['characters/anna']
            if end is None:
                del record['intimacy.willingness']
            else:
                record['intimacy.willingness'] = end
            with self.subTest(end=end), self.assertRaisesRegex(ValueError, '属性期限'):
                property_lifecycle.decode(broken)
