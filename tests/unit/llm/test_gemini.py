import asyncio

import httpx
import pytest
from google.genai import errors
from pydantic import BaseModel

from app.llm.base import LLMError
from app.llm.gemini import GeminiClient, classify


class Out(BaseModel):
    value: int


def api_error(code: int, details: list | None = None) -> errors.APIError:
    body = {"error": {"code": code, "message": "m", "status": "S", "details": details or []}}
    return errors.APIError(code, body)


@pytest.mark.parametrize(
    ("code", "kind", "retryable"),
    [
        (429, "rate_limited", True),
        (500, "overloaded", True),
        (503, "overloaded", True),
        (504, "overloaded", True),
        (400, "bad_request", False),
        (401, "auth", False),
        (403, "auth", False),
        (404, "model_not_found", False),
    ],
)
def test_classify(code, kind, retryable):
    err = classify(api_error(code))
    assert (err.kind, err.retryable) == (kind, retryable)
    assert str(code) in str(err)


def test_retry_delay_read_from_error_body():
    info = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "34s"}
    assert classify(api_error(429, [info])).retry_after == 34


def test_no_retry_delay_means_none():
    assert classify(api_error(429)).retry_after is None


# --- the client itself, with the network call replaced


def client(**overrides) -> GeminiClient:
    options = {"api_key": "test-key", "model": "m", "timeout_s": 5, "max_concurrent": 2}
    return GeminiClient(**(options | overrides))


def replace_call(c: GeminiClient, fn) -> None:
    c._client.aio.models.generate_content = fn


async def test_timeout_becomes_retryable_llm_error():
    c = client(timeout_s=0.05)

    async def hang(**_kwargs):
        await asyncio.sleep(10)

    replace_call(c, hang)
    with pytest.raises(LLMError) as err:
        await c.extract(system="s", prompt="p", schema=Out)
    assert (err.value.kind, err.value.retryable) == ("timeout", True)


async def test_network_error_is_retryable():
    c = client()

    async def reset(**_kwargs):
        raise httpx.ConnectError("connection reset")

    replace_call(c, reset)
    with pytest.raises(LLMError) as err:
        await c.extract(system="s", prompt="p", schema=Out)
    assert (err.value.kind, err.value.retryable) == ("network", True)


async def test_api_error_is_classified():
    c = client()

    async def busy(**_kwargs):
        raise api_error(503)

    replace_call(c, busy)
    with pytest.raises(LLMError) as err:
        await c.extract(system="s", prompt="p", schema=Out)
    assert err.value.kind == "overloaded"


async def test_sends_the_json_schema_and_parses_the_reply():
    c = client()
    seen = {}

    class Usage:
        prompt_token_count = 12
        candidates_token_count = 3
        thoughts_token_count = None  # a model that didn't think

    class Response:
        text = '{"value": 42}'
        usage_metadata = Usage()

    async def ok(**kwargs):
        seen.update(kwargs)
        return Response()

    replace_call(c, ok)
    result = await c.extract(system="sys", prompt="p", schema=Out)
    assert result.data == Out(value=42)
    assert (result.input_tokens, result.output_tokens) == (12, 3)
    assert seen["config"].response_json_schema == Out.model_json_schema()
    assert seen["config"].temperature == 0


async def test_concurrency_limit_per_model():
    c = client(max_concurrent=2)
    in_flight = peak = 0

    class Response:
        text = '{"value": 1}'
        usage_metadata = None

    async def slow(**_kwargs):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.02)
        in_flight -= 1
        return Response()

    replace_call(c, slow)
    await asyncio.gather(*(c.extract(system="s", prompt="p", schema=Out) for _ in range(6)))
    assert peak == 2


# --- attempt records


class Recorder:
    def __init__(self) -> None:
        self.attempts = []

    async def __call__(self, attempt) -> None:
        self.attempts.append(attempt)


def response(text: str, prompt_tokens: int = 0, output_tokens: int = 0, thoughts: int = 0):
    class Usage:
        prompt_token_count = prompt_tokens
        candidates_token_count = output_tokens
        thoughts_token_count = thoughts

    class Response:
        usage_metadata = Usage()

    Response.text = text
    return Response()


async def test_success_is_reported_with_tokens():
    c = client()

    async def ok(**_kwargs):
        return response('{"value": 1}', 100, 20)

    replace_call(c, ok)
    rec = Recorder()
    await c.extract(system="s", prompt="p", schema=Out, on_attempt=rec)
    [a] = rec.attempts
    assert (a.provider, a.model, a.status, a.error_kind) == ("gemini", "m", "ok", None)
    assert (a.input_tokens, a.output_tokens) == (100, 20)


async def test_thinking_tokens_count_as_output():
    # Gemini bills thinking at the output price, but candidates_token_count leaves it out:
    # without this, cost and the budget would be under-counted.
    c = client()

    async def thinks(**_kwargs):
        return response('{"value": 1}', 100, 20, thoughts=300)

    replace_call(c, thinks)
    rec = Recorder()
    result = await c.extract(system="s", prompt="p", schema=Out, on_attempt=rec)
    assert (result.input_tokens, result.output_tokens) == (100, 320)
    [a] = rec.attempts
    assert a.output_tokens == 320


async def test_failure_is_reported_too():
    c = client()

    async def busy(**_kwargs):
        raise api_error(503)

    replace_call(c, busy)
    rec = Recorder()
    with pytest.raises(LLMError):
        await c.extract(system="s", prompt="p", schema=Out, on_attempt=rec)
    [a] = rec.attempts
    assert (a.status, a.error_kind, a.input_tokens) == ("error", "overloaded", 0)


async def test_invalid_output_still_reports_the_tokens_it_cost():
    c = client()

    async def nonsense(**_kwargs):
        return response('{"value": "x"}', 100, 20)

    replace_call(c, nonsense)
    rec = Recorder()
    with pytest.raises(LLMError):
        await c.extract(system="s", prompt="p", schema=Out, on_attempt=rec)
    [a] = rec.attempts
    assert (a.status, a.error_kind) == ("error", "invalid_output")
    assert (a.input_tokens, a.output_tokens) == (100, 20)  # Google bills these
