import pytest
from pydantic import BaseModel

from app.llm.base import LLMError
from app.llm.retry import ResilientLLM, RetryPolicy, backoff_delay
from fake_llm import FakeLLM, bad_request, overloaded, rate_limited

OK = '{"value": 1}'


class Out(BaseModel):
    value: int


class Sleeps:
    """Records requested sleeps instead of waiting, so retry tests run instantly."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def make(*chain: FakeLLM, attempts: int = 3) -> tuple[ResilientLLM, Sleeps]:
    sleeps = Sleeps()
    llm = ResilientLLM(list(chain), RetryPolicy(max_attempts=attempts), sleep=sleeps)
    return llm, sleeps


async def run(llm: ResilientLLM):
    return await llm.extract(system="s", prompt="p", schema=Out)


# --- backoff


def test_backoff_doubles_up_to_the_cap():
    policy = RetryPolicy(base_delay_s=1, max_delay_s=10)
    ceilings = [backoff_delay(n, policy, rand=lambda: 1.0) for n in range(1, 7)]
    assert ceilings == [1, 2, 4, 8, 10, 10]


def test_backoff_is_random_between_zero_and_ceiling():
    policy = RetryPolicy(base_delay_s=1, max_delay_s=10)
    assert backoff_delay(3, policy, rand=lambda: 0.0) == 0
    assert backoff_delay(3, policy, rand=lambda: 0.5) == 2
    for _ in range(100):
        assert 0 <= backoff_delay(3, policy) <= 4


# --- retries on one model


async def test_success_first_try_never_sleeps():
    primary = FakeLLM(script=[OK])
    llm, sleeps = make(primary)
    result = await run(llm)
    assert result.data == Out(value=1)
    assert len(primary.calls) == 1
    assert sleeps.delays == []


async def test_429_429_ok():
    primary = FakeLLM(script=[rate_limited(), rate_limited(), OK])
    llm, sleeps = make(primary)
    assert (await run(llm)).data.value == 1
    assert len(primary.calls) == 3
    assert len(sleeps.delays) == 2
    assert 0 <= sleeps.delays[0] <= 1 and 0 <= sleeps.delays[1] <= 2


async def test_retry_after_is_honoured():
    primary = FakeLLM(script=[rate_limited(retry_after=7), OK])
    llm, sleeps = make(primary)
    await run(llm)
    assert sleeps.delays == [7]


async def test_non_retryable_error_is_not_retried():
    primary = FakeLLM(script=[bad_request()])
    llm, sleeps = make(primary)
    with pytest.raises(LLMError) as err:
        await run(llm)
    assert err.value.kind == "bad_request"
    assert len(primary.calls) == 1
    assert sleeps.delays == []


async def test_invalid_output_is_not_retried():
    primary = FakeLLM(script=['{"value": "not a number"}'])
    llm, _ = make(primary)
    with pytest.raises(LLMError) as err:
        await run(llm)
    assert err.value.kind == "invalid_output"
    assert "not a number" not in str(err.value)  # no output text in the message


# --- fallback


async def test_falls_back_after_attempts_run_out():
    primary = FakeLLM(script=[overloaded()] * 3, name="primary")
    fallback = FakeLLM(script=[OK], name="fallback")
    llm, sleeps = make(primary, fallback, attempts=3)
    result = await run(llm)
    assert result.model == "fallback"
    assert len(primary.calls) == 3
    assert len(fallback.calls) == 1
    assert len(sleeps.delays) == 2  # between the 3 primary attempts, none before fallback


async def test_long_retry_after_skips_straight_to_fallback():
    primary = FakeLLM(script=[rate_limited(retry_after=3600)], name="primary")
    fallback = FakeLLM(script=[OK], name="fallback")
    llm, sleeps = make(primary, fallback)
    assert (await run(llm)).model == "fallback"
    assert sleeps.delays == []  # didn't wait an hour


async def test_non_retryable_error_moves_to_fallback():
    primary = FakeLLM(script=[bad_request()], name="primary")
    fallback = FakeLLM(script=[OK], name="fallback")
    llm, _ = make(primary, fallback)
    assert (await run(llm)).model == "fallback"


async def test_everything_fails_raises_the_last_error():
    primary = FakeLLM(script=[overloaded()] * 2, name="primary")
    fallback = FakeLLM(script=[overloaded(), bad_request()], name="fallback")
    llm, _ = make(primary, fallback, attempts=2)
    with pytest.raises(LLMError) as err:
        await run(llm)
    assert err.value.kind == "bad_request"
    assert len(primary.calls) == 2 and len(fallback.calls) == 2


def test_name_shows_the_chain():
    llm, _ = make(FakeLLM(name="a"), FakeLLM(name="b"))
    assert llm.name == "a -> b"


def test_empty_chain_rejected():
    with pytest.raises(ValueError):
        ResilientLLM([])


# --- attempt records (for cost logging)


async def test_every_attempt_is_reported_with_its_number():
    primary = FakeLLM(script=[overloaded(), overloaded()], name="primary")
    fallback = FakeLLM(script=[OK], name="fallback")
    llm, _ = make(primary, fallback, attempts=2)
    seen = []

    async def record(attempt):
        seen.append((attempt.model, attempt.attempt, attempt.status, attempt.error_kind))

    await llm.extract(system="s", prompt="p", schema=Out, on_attempt=record)
    assert seen == [
        ("primary", 1, "error", "overloaded"),
        ("primary", 2, "error", "overloaded"),
        ("fallback", 1, "ok", None),
    ]


async def test_an_exception_from_the_hook_stops_retrying():
    class Stop(Exception):
        pass

    primary = FakeLLM(script=[overloaded(), OK])
    llm, sleeps = make(primary)

    async def record(_attempt):
        raise Stop

    with pytest.raises(Stop):
        await llm.extract(system="s", prompt="p", schema=Out, on_attempt=record)
    assert len(primary.calls) == 1  # never retried
    assert sleeps.delays == []
