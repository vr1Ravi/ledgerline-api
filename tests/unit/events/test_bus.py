import asyncio
import uuid

import pytest

from app.events import bus as bus_module
from app.events.bus import EventBus, JobStream
from app.events.models import CostUpdated, JobCompleted, JobFailed, PageStarted


def done() -> JobCompleted:
    return JobCompleted(pages_done=1, pages_failed=0, pages_needing_review=0, cost_paise=0)


async def collect(sub, limit: float = 1.0) -> list:
    """Every event the subscription yields, until it ends (fails if it doesn't end)."""

    async def run():
        return [e async for e in sub.events()]

    return await asyncio.wait_for(run(), limit)


def seqs(events) -> list[int]:
    return [e.seq for e in events]


# --- numbering and history


def test_events_are_numbered_from_one():
    stream = JobStream(uuid.uuid4())
    first = stream.publish(PageStarted(page=1))
    second = stream.publish(PageStarted(page=2))
    assert (first.seq, second.seq) == (1, 2)
    assert seqs(stream.history) == [1, 2]


def test_nothing_is_published_after_the_final_event():
    stream = JobStream(uuid.uuid4())
    stream.publish(done())
    assert stream.closed
    assert stream.publish(PageStarted(page=1)) is None
    assert seqs(stream.history) == [1]


# --- live delivery


async def test_subscriber_gets_live_events_in_order_and_ends_after_the_final_one():
    stream = JobStream(uuid.uuid4())
    sub = stream.subscribe()
    task = asyncio.create_task(collect(sub))
    await asyncio.sleep(0)  # let it start waiting
    for page in (1, 2, 3):
        stream.publish(PageStarted(page=page))
    stream.publish(done())
    events = await task
    assert seqs(events) == [1, 2, 3, 4]
    assert events[-1].type == "job.completed"


async def test_every_subscriber_gets_every_event():
    stream = JobStream(uuid.uuid4())
    a, b = stream.subscribe(), stream.subscribe()
    stream.publish(PageStarted(page=1))
    stream.publish(done())
    assert seqs(await collect(a)) == seqs(await collect(b)) == [1, 2]


# --- replay (Last-Event-ID)


async def test_late_subscriber_gets_history_then_live_events():
    stream = JobStream(uuid.uuid4())
    stream.publish(PageStarted(page=1))
    stream.publish(PageStarted(page=2))
    sub = stream.subscribe()
    stream.publish(PageStarted(page=3))
    stream.publish(done())
    assert seqs(await collect(sub)) == [1, 2, 3, 4]


async def test_reconnect_after_an_id_gets_only_what_it_missed():
    stream = JobStream(uuid.uuid4())
    for page in (1, 2, 3):
        stream.publish(PageStarted(page=page))
    sub = stream.subscribe(after=2)
    stream.publish(done())
    assert seqs(await collect(sub)) == [3, 4]  # no gap, no duplicate


async def test_subscribing_to_a_finished_job_replays_and_ends():
    stream = JobStream(uuid.uuid4())
    stream.publish(PageStarted(page=1))
    stream.publish(done())
    assert seqs(await collect(stream.subscribe())) == [1, 2]
    assert seqs(await collect(stream.subscribe(after=1))) == [2]
    assert stream.subscribers == set()  # nothing registered on a closed stream


async def test_reconnect_after_the_final_event_ends_at_once():
    stream = JobStream(uuid.uuid4())
    stream.publish(done())
    assert await collect(stream.subscribe(after=1)) == []


# --- backpressure


async def test_slow_subscriber_is_dropped_and_the_publisher_never_waits(monkeypatch):
    monkeypatch.setattr(bus_module, "QUEUE_SIZE", 3)
    stream = JobStream(uuid.uuid4())
    slow = stream.subscribe()
    for page in range(1, 6):  # 5 events into a queue of 3, with nobody reading
        stream.publish(PageStarted(page=page))  # plain call: it can't block
    assert slow.overflowed
    assert slow not in stream.subscribers

    # It still gets what fitted, then ends instead of waiting forever...
    got = await collect(slow)
    assert seqs(got) == [1, 2, 3]

    # ...and reconnecting from the last id it saw replays the rest: no gap.
    stream.publish(done())
    rest = await collect(stream.subscribe(after=got[-1].seq))
    assert seqs(rest) == [4, 5, 6]


async def test_one_slow_subscriber_does_not_affect_another(monkeypatch):
    monkeypatch.setattr(bus_module, "QUEUE_SIZE", 2)
    stream = JobStream(uuid.uuid4())
    slow = stream.subscribe()
    fast = stream.subscribe()
    received = []

    async def read():
        async for e in fast.events():
            received.append(e.seq)

    task = asyncio.create_task(read())
    for page in range(1, 6):
        stream.publish(PageStarted(page=page))
        await asyncio.sleep(0)  # the fast reader keeps up
    stream.publish(done())
    await asyncio.wait_for(task, 1)
    assert slow.overflowed
    assert received == [1, 2, 3, 4, 5, 6]


# --- no leaks


async def test_leaving_early_unsubscribes():
    stream = JobStream(uuid.uuid4())
    sub = stream.subscribe()
    stream.publish(PageStarted(page=1))
    events = sub.events()
    assert (await anext(events)).seq == 1
    assert sub in stream.subscribers
    await events.aclose()  # what happens when the client disconnects
    assert stream.subscribers == set()


async def test_a_cancelled_reader_unsubscribes():
    stream = JobStream(uuid.uuid4())
    sub = stream.subscribe()
    task = asyncio.create_task(collect(sub, limit=10))
    await asyncio.sleep(0.01)  # waiting on the empty queue
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stream.subscribers == set()


async def test_the_final_event_releases_every_subscriber():
    stream = JobStream(uuid.uuid4())
    subs = [stream.subscribe() for _ in range(3)]
    stream.publish(done())
    assert stream.subscribers == set()
    for sub in subs:
        assert seqs(await collect(sub)) == [1]


# --- the bus


def test_bus_publishes_to_the_right_job():
    bus = EventBus()
    a, b = uuid.uuid4(), uuid.uuid4()
    bus.open(a)
    bus.open(b)
    bus.publish(a, CostUpdated(spent_paise=10, limit_paise=2000))
    assert len(bus.get(a).history) == 1
    assert bus.get(b).history == []


def test_unknown_job_is_ignored():
    bus = EventBus()
    assert bus.get(uuid.uuid4()) is None
    assert bus.publish(uuid.uuid4(), PageStarted(page=1)) is None


def test_finished_streams_are_forgotten_after_a_while():
    now = [1000.0]
    bus = EventBus(keep_finished_s=600, clock=lambda: now[0])
    finished, running = uuid.uuid4(), uuid.uuid4()
    bus.open(finished)
    bus.open(running)
    bus.publish(finished, JobFailed(error="x", cost_paise=0))

    now[0] += 599
    bus.open(uuid.uuid4())  # tidying happens on open
    assert bus.get(finished) is not None  # still replayable

    now[0] += 2
    bus.open(uuid.uuid4())
    assert bus.get(finished) is None
    assert bus.get(running) is not None  # a running job is never forgotten
