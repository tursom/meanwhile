"""Native event accounts: authorization at capture, local projection thereafter."""

from copy import deepcopy
import unittest

from compiler import canonical
from domains.experience import encode, project, strengthen
from worldgraph import Event, WorldGraph


DAY = 24 * 60


class ExperienceTest(unittest.TestCase):
    def setUp(self):
        self.event = Event(summary='万斯掉了卡尺', participants=['vance'], witnesses=['mick', 'ann'],
                           perspectives={'mick': '我猜她以为有人在偷听', 'ann': '只听见金属声'}).model_dump()
        self.now = dict(turn=4, minute=73)

    def capture(self, who='mick', *, imported=False):
        return encode(who, 'clatter', self.event, 0, imported=imported, **self.now)

    def test_private_override_never_reads_default_or_keeps_other_accounts(self):
        class GuardedEvent(dict):
            def __getitem__(self, key):
                if key == 'summary':
                    raise AssertionError('objective summary was not granted')
                return super().__getitem__(key)

        self.event = GuardedEvent(self.event)
        record = self.capture()
        self.assertEqual((record['subject'], record['seq'], record['imported']), ('mick', 0, False))
        self.assertEqual(record['epistemic_source'], 'reported')
        self.event.update(summary='另一人做了别的事', participants=['other'], witnesses=['mick'])
        self.event['perspectives'].pop('ann')
        self.assertEqual(self.capture(), record)
        self.event['perspectives'].clear()
        self.event.clear()
        restored = canonical.loads(canonical.canonical_bytes(record))
        expected = dict(event='clatter', role='core.Witnessed', summary='我猜她以为有人在偷听')
        project(restored, **self.now).clear()
        self.assertEqual(project(restored, **self.now), expected)
        self.assertEqual(restored, record)

    def test_import_and_sparse_default_are_subject_specific(self):
        original = deepcopy(self.event)
        record = self.capture('vance', imported=True)
        self.assertTrue(record['imported'])
        self.assertEqual(record['epistemic_source'], 'imported')
        self.assertEqual(project(record, **self.now),
                         dict(event='clatter', role='core.Participated', summary='万斯掉了卡尺'))
        self.assertEqual(project(self.capture('ann'), **self.now)['summary'], '只听见金属声')
        self.assertEqual(self.event, original)
        self.event['perspectives']['vance'] = '我一向觉得她认错人了'
        self.assertEqual(project(self.capture('vance'), **self.now)['summary'], '我一向觉得她认错人了')
        self.assertNotIn('认错', str(record))

    def test_no_grant_by_perspective_alone_or_fallback_on_bad_override(self):
        for change in (dict(witnesses=[]), dict(participants=['mick']), dict(witnesses='mick'),
                       dict(perspectives={'mick': None}), dict(perspectives={'mick': ' '})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                encode('mick', 'clatter', self.event | change, 1, imported=True, **self.now)

    def test_lazy_world_minutes_and_no_revival(self):
        record = self.capture()
        before = deepcopy(record)
        expected = project(record, **self.now)
        end = 73 + 568 * DAY  # base 100, stability 8: first 29 (impression)
        for minute in (73, 73 + 248 * DAY, end - 1):
            self.assertEqual(project(record, turn=10**6, minute=minute), expected)
        self.assertIsNone(project(record, turn=5, minute=end))
        self.assertIsNone(strengthen(record, turn=5, minute=end))
        self.assertIsNone(project(record, turn=4, minute=72))
        self.assertIsNone(project(record, turn=3, minute=73))
        self.assertEqual(record, before)
        for bad in (False, -1, 73.0, None):
            with self.subTest(minute=bad), self.assertRaises(ValueError):
                project(record, turn=4, minute=bad)

    def test_explicit_rehearsal_uses_remaining_value_once(self):
        record = self.capture(imported=True)
        at = dict(turn=5, minute=73 + 400 * DAY)
        updated = strengthen(record, **at)
        self.assertEqual((updated['base'], updated['stability']), (70, 12))
        self.assertEqual(strengthen(updated, **at), updated)
        self.assertEqual(updated['epistemic_source'], 'imported')
        self.assertEqual(record, self.capture(imported=True))
        later = dict(turn=6, minute=73 + 600 * DAY)
        self.assertIsNone(project(record, **later))
        self.assertEqual(project(updated, **later), project(record, **self.now))

    def test_explicit_scope_never_backfills_from_world(self):
        class NoEvents(dict):
            def items(self):
                raise AssertionError('scope reads must not enumerate world events')

        world = WorldGraph._from_validated(dict(characters={'keeper': {}, 'traveler': {}},
                                                tracking=dict(turn=3), world=dict(elapsed_minutes=600 * DAY),
                                                graph=dict(events=NoEvents())))
        self.assertEqual(world.audit_accounts('keeper', scope=[]), [])

        def account(who, seq, day):
            return encode(who, f'e{seq}', dict(summary=str(seq), witnesses=[who]), seq,
                          imported=False, turn=0, minute=day * DAY)

        # A stronger old account can outlive a more recent one.
        old = strengthen(account('keeper', 0, 0), turn=1, minute=120 * DAY)
        records = [account('keeper', 3, 600), account('traveler', 2, 200), account('keeper', 1, 1), old]
        views = world.audit_accounts('keeper', 2, scope=iter(records))
        self.assertEqual([v['event'] for v in views], ['e0', 'e3'])
        self.assertEqual(world.audit_accounts('keeper', 1, scope=records), views[-1:])


if __name__ == '__main__':
    unittest.main()
