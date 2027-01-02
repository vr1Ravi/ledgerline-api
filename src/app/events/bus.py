"""Per-job event streams: the pipeline publishes, each SSE connection subscribes.

Events are kept in memory, numbered 1, 2, 3... per job, so a client that reconnects with
Last-Event-ID gets exactly what it missed. Jobs don't survive a restart (see
fail_interrupted_jobs), so neither do their events. Single process only, like JobRunner.

Backpressure: publish() never waits. Each subscriber has a bounded queue; a subscriber
that falls too far behind is dropped, its stream ends, and the client reconnects with
Last-Event-ID to replay the rest from history. A slow browser can't slow down a job.
"""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Callable

from app.events.models import Event, is_final

QUEUE_SIZE = 256  # live events a subscriber may fall behind before it is dropped
KEEP_FINISHED_S = 600.0  # a finished job's events stay replayable this long


class Subscription:
    """One connection's view of a job: the events it missed first, then live ones."""

    def __init__(self, stream: "JobStream", backlog: list[Event], live: bool) -> None:
        self._stream = stream
        self._backlog = backlog
        self._queue: asyncio.Queue[Event] = asyncio.Queue(QUEUE_SIZE)
        self._live = live  # False: no more events will come (job ended, or we were dropped)
        self.overflowed = False

    def offer(self, event: Event) -> None:
        """Called by publish. Never waits: a full queue drops this subscriber instead."""
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            self.overflowed = True
            self._live = False
            self._stream.unsubscribe(self)

    async def events(self) -> AsyncIterator[Event]:
        try:
            for event in self._backlog:
                yield event
                if is_final(event):
                    return
            while self._live or not self._queue.empty():
                event = await self._queue.get()
                yield event
                if is_final(event):
                    return
        finally:
            # Runs on every exit: the end of the job, a drop, or the client going away.
            self._stream.unsubscribe(self)


class JobStream:
    def __init__(self, job_id: uuid.UUID, clock: Callable[[], float] = time.monotonic) -> None:
        self.job_id = job_id
        self._clock = clock
        self.history: list[Event] = []
        self.subscribers: set[Subscription] = set()
        self.finished_at: float | None = None  # monotonic time of the final event

    @property
    def closed(self) -> bool:
        return bool(self.history) and is_final(self.history[-1])

    def publish(self, event: Event) -> Event | None:
        """Number the event, keep it, and hand it to every subscriber. Never waits.
        Returns None, and drops the event, if the job has already ended."""
        if self.closed:
            return None
        event = event.model_copy(update={"seq": len(self.history) + 1})
        self.history.append(event)
        for sub in list(self.subscribers):  # a copy: offer() may unsubscribe
            sub.offer(event)
        if is_final(event):
            self.subscribers.clear()  # each queue already holds the final event
            self.finished_at = self._clock()
        return event

    def subscribe(self, after: int = 0) -> Subscription:
        """Events with seq > after: history first, then live.

        No await in here: the backlog is copied and the queue registered in one step,
        so no event can be published in between and be missed or sent twice.
        """
        sub = Subscription(self, self.history[after:], live=not self.closed)
        if not self.closed:
            self.subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self.subscribers.discard(sub)


class EventBus:
    """Every job's stream, by job id."""

    def __init__(
        self,
        keep_finished_s: float = KEEP_FINISHED_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._streams: dict[uuid.UUID, JobStream] = {}
        self._keep_finished_s = keep_finished_s
        self._clock = clock  # injectable, so tests don't wait ten minutes

    def open(self, job_id: uuid.UUID) -> JobStream:
        self._forget_old()  # tidy up here: no background task to manage
        stream = self._streams[job_id] = JobStream(job_id, self._clock)
        return stream

    def get(self, job_id: uuid.UUID) -> JobStream | None:
        return self._streams.get(job_id)

    def publish(self, job_id: uuid.UUID, event: Event) -> Event | None:
        stream = self._streams.get(job_id)
        return stream.publish(event) if stream is not None else None

    def _forget_old(self) -> None:
        now = self._clock()
        old = [
            job_id
            for job_id, s in self._streams.items()
            if s.finished_at is not None and now - s.finished_at > self._keep_finished_s
        ]
        for job_id in old:
            del self._streams[job_id]
