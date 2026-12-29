"""A scripted stand-in for the LLM, used only in tests. Not part of the app."""

import asyncio
import time
from collections.abc import Callable

from pydantic import BaseModel

from app.llm.base import AttemptHook, LLMError, LLMResult, parse_output, report_attempt

Responder = Callable[[str], str | Exception]


def _empty_page(_prompt: str) -> str:
    return '{"opening_balance": null, "closing_balance": null, "rows": []}'


def overloaded() -> LLMError:
    return LLMError("gemini unavailable (503)", kind="overloaded", retryable=True)


def rate_limited(retry_after: float | None = None) -> LLMError:
    return LLMError(
        "gemini rate limited (429)", kind="rate_limited", retryable=True, retry_after=retry_after
    )


def bad_request() -> LLMError:
    return LLMError("gemini rejected the request (400)", kind="bad_request", retryable=False)


class FakeLLM:
    """Behaves like a provider client. Costs nothing, never flaky.

    respond(prompt) returns the reply JSON text, or an Exception to raise.
    script: a list of replies used in order, one per call (overrides respond).
    """

    def __init__(
        self,
        respond: Responder = _empty_page,
        *,
        script: list[str | Exception] | None = None,
        delay: float = 0.0,
        name: str = "fake",
    ) -> None:
        self.respond = respond
        self.script = list(script) if script is not None else None
        self.delay = delay
        self.name = name
        self.calls: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def extract[T: BaseModel](
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        on_attempt: AttemptHook | None = None,
    ) -> LLMResult[T]:
        self.calls.append(prompt)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        started = time.perf_counter()
        tokens_in = len(prompt) // 4
        try:
            await asyncio.sleep(self.delay)
            reply = self.script.pop(0) if self.script is not None else self.respond(prompt)
            if isinstance(reply, LLMError):
                await report_attempt(
                    on_attempt, provider="fake", model=self.name, started=started, error=reply
                )
                raise reply
            if isinstance(reply, Exception):
                raise reply  # a bug, not a provider error: nothing to record
            tokens_out = len(reply) // 4
            try:
                data = parse_output(schema, reply)
            except LLMError as e:
                await report_attempt(
                    on_attempt,
                    provider="fake",
                    model=self.name,
                    started=started,
                    input_tokens=tokens_in,
                    output_tokens=tokens_out,
                    error=e,
                )
                raise
            latency_ms = await report_attempt(
                on_attempt,
                provider="fake",
                model=self.name,
                started=started,
                input_tokens=tokens_in,
                output_tokens=tokens_out,
            )
            return LLMResult(
                data=data,
                model=self.name,
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                latency_ms=latency_ms,
            )
        finally:
            self.in_flight -= 1
