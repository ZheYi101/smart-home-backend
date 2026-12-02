import asyncio

from app.domain.devices import utc_now


class EventBus:
    """向所有 WebSocket 订阅者广播运行时事件。"""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def publish(self, message_type: str, data: dict) -> None:
        message = {"type": message_type, "data": data, "at": utc_now()}
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                # A slow client must not block device execution.
                pass
