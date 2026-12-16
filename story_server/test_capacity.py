"""Capacity tests with synthetic workers and temporary deployment roots only."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from anyio import from_thread, to_thread
from fastapi import HTTPException

from story_server.capacity import Scheduler, disk_check, disk_reservation


class CapacityTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        for name in list(os.environ):
            if name.startswith(('STORY_COMPUTE_', 'STORY_SSE_', 'STORY_DISK_', 'STORY_ARCHIVE_')):
                del os.environ[name]

    @contextmanager
    def status(self, code):
        with self.assertRaises(HTTPException) as error:
            yield
        self.assertEqual(error.exception.status_code, code)


class Compute(CapacityTest, unittest.IsolatedAsyncioTestCase):
    async def block(self, scheduler, user='a'):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def work():
            entered.set()
            self.assertTrue(release.wait(5))

        task = asyncio.create_task(scheduler.run(user, work))
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        return task, release

    async def test_round_robin_fifo_and_request_context(self):
        scheduler = Scheduler(1)
        first, release = await self.block(scheduler)
        request = ContextVar('request')
        order = []
        tasks = []
        for label in ['a1', 'a2', 'b1', 'b2', 'c1']:
            request.set(label)
            tasks.append(asyncio.create_task(scheduler.run(label[0], lambda: order.append(request.get()))))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, *tasks)
        self.assertEqual(order, ['b1', 'c1', 'a1', 'b2', 'a2'])

    async def test_per_user_slots_leave_peer_and_default_threads_available(self):
        scheduler = Scheduler(2)
        first, release = await self.block(scheduler)
        second = asyncio.create_task(scheduler.run('a', lambda: 2))
        await asyncio.sleep(0)
        self.assertEqual(to_thread.current_default_thread_limiter().borrowed_tokens, 0)
        self.assertNotEqual(await asyncio.wait_for(scheduler.run('b', threading.get_ident), 2),
                            threading.get_ident())
        self.assertFalse(second.done())
        release.set()
        await first
        self.assertEqual(await second, 2)

    async def test_global_and_personal_queue_caps_and_cancel(self):
        os.environ.update(STORY_COMPUTE_QUEUE_PER_USER='1', STORY_COMPUTE_QUEUE='2')
        scheduler = Scheduler(1)
        first, release = await self.block(scheduler)
        ran = []
        second = asyncio.create_task(scheduler.run('a', lambda: ran.append('cancelled')))
        await asyncio.sleep(0)
        with self.status(429):
            await scheduler.run('a', self.fail)
        peer = asyncio.create_task(scheduler.run('b', lambda: ran.append('b')))
        await asyncio.sleep(0)
        with self.status(429):
            await scheduler.run('c', self.fail)
        second.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await second
        replacement = asyncio.create_task(scheduler.run('a', lambda: ran.append('a')))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, peer, replacement)
        self.assertEqual(ran, ['b', 'a'])

    async def test_cancel_running_holds_worker_until_exit(self):
        scheduler = Scheduler(1)
        first, release = await self.block(scheduler)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        peer = asyncio.create_task(scheduler.run('b', release.is_set))
        await asyncio.sleep(.02)
        release.set()
        self.assertTrue(await peer)

    async def test_queue_expiry_and_callable_errors_release_slots(self):
        os.environ.update(STORY_COMPUTE_QUEUE_PER_USER='1', STORY_COMPUTE_QUEUE_SECONDS='.03')
        scheduler = Scheduler(1)
        first, release = await self.block(scheduler)
        with self.status(429):
            await scheduler.run('a', self.fail)
        release.set()
        await first

        def fail():
            raise TimeoutError('from callable')

        with self.assertRaisesRegex(TimeoutError, 'from callable'):
            await scheduler.run('a', fail)
        self.assertEqual(await scheduler.run('a', lambda: 7), 7)

    async def test_deadline_signals_cooperative_worker(self):
        os.environ['STORY_COMPUTE_TIMEOUT_SECONDS'] = '.1'
        scheduler = Scheduler(1)
        cancelled = threading.Event()

        def work():
            try:
                for _ in range(200):
                    from_thread.check_cancelled()
                    cancelled.wait(.01)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        with self.status(504):
            await scheduler.run('a', work)
        self.assertTrue(await scheduler.run('b', cancelled.is_set))


class Limits(CapacityTest):
    def test_reuse_across_loops(self):
        scheduler = Scheduler(1)
        for i in range(2):
            self.assertEqual(asyncio.run(scheduler.run('a', lambda: i)), i)

    def test_configuration(self):
        with self.assertRaises(ValueError):
            Scheduler(0)
        for name, value in [('STORY_COMPUTE_PER_USER', '0'), ('STORY_COMPUTE_QUEUE', '-1'),
                            ('STORY_COMPUTE_TIMEOUT_SECONDS', 'inf'), ('STORY_SSE_LIMIT', 'no')]:
            with patch.dict(os.environ, {name: value}), self.assertRaisesRegex(ValueError, name):
                Scheduler(1)

    def test_streams_share_user_and_global_limits_and_release_on_error(self):
        os.environ.update(STORY_SSE_PER_USER='1', STORY_SSE_LIMIT='2')
        scheduler = Scheduler(1)
        with scheduler.subscribe('a'):
            with self.status(429), scheduler.subscribe('a'):
                self.fail()
            with self.assertRaises(KeyError), scheduler.subscribe('b'):
                with self.status(429), scheduler.subscribe('c'):
                    self.fail()
                raise KeyError
            with scheduler.subscribe('c'):
                pass
        with scheduler.subscribe('a'):
            pass


class Disk(CapacityTest):
    def setUp(self):
        super().setUp()
        users = Path(self.enterContext(TemporaryDirectory())) / 'users'
        self.a, self.b = users / 'a', users / 'b'
        self.a.mkdir(parents=True)
        self.b.mkdir()
        os.environ.update(STORY_DISK_USER_BYTES='10', STORY_DISK_GLOBAL_BYTES='20',
                          STORY_DISK_HEADROOM_BYTES='2')

    def test_all_private_and_stale_temporary_files_count(self):
        for filename in ['saves/hot', 'saves/cold.tar', 'player_content/pkg', 'workshop/blobs/id', '.tmp/wip']:
            path = self.a / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'12')
        disk_check(self.a)
        with self.status(507):
            disk_check(self.a, 1)
        disk_check(self.b, 10)
        (self.a / '.tmp/wip').unlink()
        disk_check(self.a, 2)

    def test_staged_final_check_no_double_charge_and_no_early_savings(self):
        original = self.a / 'save'
        original.write_bytes(b'1234')
        staged = self.a / '.tmp'
        with disk_reservation(self.a, 6):
            staged.write_bytes(b'12345')
            disk_check(self.a, 1)
            with self.status(507):
                disk_check(self.a, 2)
            staged.write_bytes(b'1234567')
            with self.status(507):
                disk_check(self.a)
                staged.replace(original)
        self.assertEqual(original.read_bytes(), b'1234')
        staged.unlink()
        with disk_reservation(self.a, 1):
            with self.status(507):
                disk_check(self.a, 2)

    def test_outstanding_peak_shared_across_threads_and_released_on_failure(self):
        with ThreadPoolExecutor(1) as pool:
            with self.assertRaises(RuntimeError), disk_reservation(self.a, 7):
                with self.status(507):
                    pool.submit(disk_check, self.a, 4).result(2)
                with self.status(507), disk_reservation(self.a, 4):
                    self.fail()
                pool.submit(disk_check, self.b, 10).result(2)
                raise RuntimeError
        disk_check(self.a, 10)

    def test_global_bytes_include_peer_and_reservations(self):
        os.environ['STORY_DISK_GLOBAL_BYTES'] = '12'
        (self.a / 'hot').write_bytes(b'1234')
        with disk_reservation(self.a, 5):
            disk_check(self.b, 3)
            with self.status(507), disk_reservation(self.b, 4):
                self.fail()
        disk_check(self.b, 8)

    def test_concurrent_staging_consumes_only_its_own_peak(self):
        os.environ['STORY_DISK_GLOBAL_BYTES'] = '15'
        with disk_reservation(self.a, 10):
            (self.a / '.tmp').write_bytes(b'123456')
            with self.status(507):
                disk_check(self.b, 6)
            with disk_reservation(self.b, 5):
                (self.b / '.tmp').write_bytes(b'12345')
                disk_check(self.b)
            disk_check(self.a, 4)

    def test_physical_headroom_includes_unwritten_peaks(self):
        with patch('story_server.capacity.shutil.disk_usage') as usage:
            usage.return_value.free = 11
            with disk_reservation(self.a, 7):
                disk_check(self.b, 2)
                with self.status(507):
                    disk_check(self.b, 3)
                usage.return_value.free = 1
                with self.status(507):
                    disk_check(self.a)

    def test_archive_loan_only_relaxes_personal_limit(self):
        os.environ.update(STORY_ARCHIVE_BYTES='5', STORY_ARCHIVE_SLOTS='1', STORY_DISK_GLOBAL_BYTES='25')
        for user in (self.a, self.b):
            (user / 'hot').write_bytes(b'1234567890')
        with self.status(507), disk_reservation(self.a, 1):
            self.fail()
        with disk_reservation(self.a, 3, archive=True):
            disk_check(self.a, 3)
            with self.status(507), disk_reservation(self.b, 1, archive=True):
                self.fail()
            with self.status(507):
                disk_check(self.a, 4)
        os.environ['STORY_ARCHIVE_SLOTS'] = '2'
        os.environ['STORY_DISK_GLOBAL_BYTES'] = '30'
        with disk_reservation(self.b, 4, archive=True):
            with self.status(507), disk_reservation(self.a, 2, archive=True):
                self.fail()
        os.environ['STORY_DISK_GLOBAL_BYTES'] = '21'
        with self.status(507), disk_reservation(self.b, 2, archive=True):
            self.fail()
        self.assertEqual((self.b / 'hot').read_bytes(), b'1234567890')

    def test_no_writes_or_link_traversal(self):
        with disk_reservation(self.a, 1):
            disk_check(self.a)
        self.assertEqual(list(self.a.iterdir()), [])
        with self.assertRaises(ValueError):
            disk_check(self.a, -1)
        with self.status(507):
            disk_check(self.a / 'missing')
        self.assertEqual(list(self.a.iterdir()), [])
        if os.name != 'nt':
            (self.a / 'link').symlink_to(self.a, target_is_directory=True)
            disk_check(self.a)
            with self.status(507):
                disk_check(self.a / 'link')
