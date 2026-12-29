"""What the pipeline needs from any LLM provider. Nothing provider-specific here."""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ValidationError


class LLMError(Exception):
    """A provider call failed. The message must never contain document text.

    kind:        short label for logs and (later) the llm_calls table
    retryable:   True if the same request may succeed later (429, 5xx, timeout, network)
    retry_after: seconds the provider asked us to wait, if it said
    """

    def __init__(
        self, message: str, *, kind: str, retryable: bool, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass(frozen=True)
class LLMResult[T: BaseModel]:
    data: T
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int


@dataclass(frozen=True)
class Attempt:
    """One call to one provider: what the llm_calls table records, retries included."""

    provider: str
    model: str
    status: str
    error_kind: str | None
    input_tokens: int
    output_tokens: int
    latency_ms: int
    attempt: int = 1  # set by ResilientLLM: 1, 2, 3... per model


AttemptHook = Callable[[Attempt], Awaitable[None]]


class LLMClient(Protocol):
    name: str  # "gemini:gemini-3.8-flash", for logs

    async def extract[T: BaseModel](
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        on_attempt: AttemptHook | None = None,
    ) -> LLMResult[T]: ...


async def report_attempt(
    on_attempt: AttemptHook | None,
    *,
    provider: str,
    model: str,
    started: float,
    input_tokens: int = 0,
    output_tokens: int = 0,
    error: LLMError | None = None,
) -> int:
    """Tell the caller about one provider call. Returns latency in ms."""
    latency_ms = int((time.perf_counter() - started) * 1000)
    if on_attempt is not None:
        await on_attempt(
            Attempt(
                provider=provider,
                model=model,
                status="error" if error else "ok",
                error_kind=error.kind if error else None,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                latency_ms=latency_ms,
            )
        )

    return latency_ms


def parse_output[T: BaseModel](schema: type[T], text: str) -> T:
    """Validate the model's JSON against the schema. Shared by every provider."""
    try:
        return schema.model_validate_json(text)
    except ValidationError as e:
        # Never put str(e) in the message: it quotes the output, which is document text.
        raise LLMError(
            f"model returned invalid JSON ({e.error_count()} errors)",
            kind="invalid_output",
            retryable=False,
        ) from e
