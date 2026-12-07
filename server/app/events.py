from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SyncEvent:
    revision: int
    source: str
    ts: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "source": self.source,
            "ts": self.ts,
        }


class EventBroadcaster:
    """In-process fan-out broadcaster for SSE revision notifications."""

    def __init__(self, max_queue_size: int = 64) -> None:
        self._subscribers: set[asyncio.Queue[SyncEvent]] = set()
        self._max_queue_size = max_queue_size

    def subscribe(self) -> asyncio.Queue[SyncEvent]:
        queue: asyncio.Queue[SyncEvent] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[SyncEvent]) -> None:
        self._subscribers.discard(queue)

    def publish(self, revision: int, source: str, ts: int | None = None) -> SyncEvent:
        event = SyncEvent(
            revision=revision,
            source=source,
            ts=ts if ts is not None else int(time.time() * 1000),
        )
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass
        return event

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)
