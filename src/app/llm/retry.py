"""Retry with exponential backoff, then fall back to the next model."""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

from pydantic import BaseModel

from app.llm.base import Attempt, AttemptHook, LLMClient, LLMError, LLMResult

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4  # per model, including the first try
    base_delay_s: float = 1.0
    max_delay_s: float = 20.0  # cap for our own backoff
    max_retry_after_s: float = 60.0  # if the provider asks for longer, move on instead


def backoff_delay(
    attempt: int, policy: RetryPolicy, rand: Callable[[], float] = random.random
) -> float:
    """Full jitter: a random wait between 0 and base * 2^(attempt-1), capped.

    Randomness spreads retries out, so many clients that failed together
    don't all retry at the same instant and overload the server again.
    """
    ceiling = min(policy.max_delay_s, policy.base_delay_s * 2 ** (attempt - 1))
    return rand() * ceiling


class ResilientLLM:
    """Looks like one LLMClient; behind it, retries each model and falls back down a chain."""

    def __init__(
        self,
        chain: list[LLMClient],
        policy: RetryPolicy = RetryPolicy(),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not chain:
            raise ValueError("need at least one model")
        self._chain = chain
        self._policy = policy
        self._sleep = sleep  # injectable, so tests don't actually wait
        self.name = " -> ".join(c.name for c in chain)

    async def extract[T: BaseModel](
        self, *, system: str, prompt: str, schema: type[T], on_attempt: AttemptHook | None = None
    ) -> LLMResult[T]:
        last_error: LLMError | None = None

        for client in self._chain:
            for attempt in range(1, self._policy.max_attempts + 1):
                try:
                    result = await client.extract(
                        system=system,
                        prompt=prompt,
                        schema=schema,
                        on_attempt=_numbered(on_attempt, attempt),
                    )
                except LLMError as e:
                    last_error = e
                    logger.warning(
                        "llm attempt failed model=%s attempt=%d kind=%s retryable=%s",
                        client.name,
                        attempt,
                        e.kind,
                        e.retryable,
                    )
                    delay = self._next_delay(e, attempt)
                    if delay is None:
                        break  # give up on this model, try the next one
                    await self._sleep(delay)
                else:
                    logger.info(
                        "llm attempt ok model=%s attempt=%d latency_ms=%d tokens=%d/%d",
                        client.name,
                        attempt,
                        result.latency_ms,
                        result.input_tokens,
                        result.output_tokens,
                    )
                    return result

        assert last_error is not None
        raise last_error

    def _next_delay(self, e: LLMError, attempt: int) -> float | None:
        """Seconds to wait before retrying the same model, or None to move on."""
        if not e.retryable or attempt >= self._policy.max_attempts:
            return None
        if e.retry_after is not None:
            if e.retry_after > self._policy.max_retry_after_s:
                return None  # too long: the next model is a better bet
            return e.retry_after
        return backoff_delay(attempt, self._policy)


def _numbered(on_attempt: AttemptHook | None, number: int) -> AttemptHook | None:
    """Wrap the hook so each record says which attempt it was."""
    if on_attempt is None:
        return None

    async def hook(record: Attempt) -> None:
        await on_attempt(replace(record, attempt=number))

    return hook
