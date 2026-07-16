"""
In-process pub/sub used to push newly-recorded error logs to any browser
tabs connected to the live dashboard's SSE stream (see api/dashboard.py).

Why in-memory instead of Redis pub/sub (which this app already has a client
for, see core/cache.py)
--------------------------------------------------------------------------
Redis pub/sub would let this fan out correctly across multiple app
instances/replicas. This project runs as a single Railway service instance,
so an in-memory broadcaster gets the same observable behavior — every
connected dashboard tab sees every error live — with zero extra
infrastructure dependency. If this app is ever horizontally scaled, this is
the one place that would need to change to publish/subscribe through Redis
instead of a local `set` of queues.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator


class ErrorLogBroadcaster:
    """Fan-out a JSON string to every currently-subscribed SSE connection."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[str]] = set()

    async def publish(self, event_json: str) -> None:
        """Push one event to every currently-connected subscriber. No-op if nobody is listening."""
        for queue in self._subscribers:
            # `put_nowait`, not `await queue.put(...)`: a slow/stalled dashboard
            # tab must never make an unrelated request's error handling block
            # on it. The queue is bounded (see `subscribe` below), so a
            # subscriber that isn't draining fast enough just starts missing
            # the oldest buffered events instead of backpressuring publishers.
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(event_json)

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[str]]:
        """Register a new subscriber queue for the duration of one SSE connection."""
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)


# Created once at import time, same lifecycle as `redis_client`/`s3_client` —
# every SSE connection and every exception handler shares this one instance.
broadcaster = ErrorLogBroadcaster()
