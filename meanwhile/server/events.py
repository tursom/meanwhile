import asyncio
from contextlib import contextmanager
import json
from threading import Lock

from meanwhile.apps.core import MeanwhileError
from meanwhile.contracts import ErrorCode


class EventBus:
    """One bus per owner. Never retain a replay log containing other users' metadata."""
    def __init__(self):
        self.lock = Lock()
        self.subscribers = {}

    @contextmanager
    def subscribe(self):
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=128)
        with self.lock:
            if len(self.subscribers) >= 16:
                raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'too many event subscriptions')
            self.subscribers[queue] = loop
        try:
            yield queue
        finally:
            with self.lock:
                del self.subscribers[queue]

    def publish(self, *, topic, workspace_id, branch, revision, view_version):
        data = json.dumps(dict(topic=topic, workspace_id=workspace_id, branch=branch,
                               revision=revision, view_version=view_version), separators=(',', ':'))

        def deliver(queue):
            if queue.full():
                # Disconnect slow readers; a new subscription starts from a fresh view.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
            else:
                queue.put_nowait(data)

        with self.lock:
            for queue, loop in self.subscribers.items():
                if not loop.is_closed():
                    loop.call_soon_threadsafe(deliver, queue)
