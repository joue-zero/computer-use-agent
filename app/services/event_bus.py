import asyncio
import threading
from collections import defaultdict
from dataclasses import dataclass

from app.schemas.session import SessionEvent


@dataclass(frozen=True)
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[SessionEvent]


class EventBus:
    """
    Thread-safe event bus for streaming session execution events over SSE.

    Runner code publishes events from background threads; SSE subscribers are
    running in the FastAPI event loop.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, list[_Subscriber]] = defaultdict(list)
        self._lock = threading.Lock()

    async def subscribe(self, session_id: str) -> asyncio.Queue[SessionEvent]:
        queue: asyncio.Queue[SessionEvent] = asyncio.Queue(maxsize=100)
        loop = asyncio.get_running_loop()
        subscriber = _Subscriber(loop=loop, queue=queue)

        with self._lock:
            self._subscribers[session_id].append(subscriber)
        return queue

    async def unsubscribe(
        self, session_id: str, queue: asyncio.Queue[SessionEvent]
    ) -> None:
        with self._lock:
            subscribers = self._subscribers.get(session_id, [])
            self._subscribers[session_id] = [
                s for s in subscribers if s.queue is not queue
            ]
            if not self._subscribers[session_id]:
                self._subscribers.pop(session_id, None)

    def publish_threadsafe(self, event: SessionEvent) -> None:
        with self._lock:
            subscribers = list(self._subscribers.get(event.session_id, []))

        # Enqueue the event on each subscriber's event loop.
        for s in subscribers:
            queue = s.queue
            loop = s.loop

            def _put(q: asyncio.Queue[SessionEvent] = queue, e: SessionEvent = event) -> None:
                if q.full():
                    _ = q.get_nowait()
                q.put_nowait(e)

            loop.call_soon_threadsafe(_put)
