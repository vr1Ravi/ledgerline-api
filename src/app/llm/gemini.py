import asyncio
import re
import time

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from app.llm.base import AttemptHook, LLMError, LLMResult, parse_output, report_attempt

_SERVER_ERRORS = {500, 502, 503, 504}


def _retry_after(e: errors.APIError) -> float | None:
    """Gemini puts the wait in the error body (RetryInfo), not always in a header."""
    response = getattr(e, "response", None)
    header = response.headers.get("retry-after") if response is not None else None
    if header and header.isdigit():
        return float(header)
    body = e.details if isinstance(e.details, dict) else {}
    for detail in body.get("error", {}).get("details", []):
        delay = detail.get("retryDelay") if isinstance(detail, dict) else None
        if isinstance(delay, str) and (m := re.fullmatch(r"(\d+(?:\.\d+)?)s", delay)):
            return float(m.group(1))
    return None


def classify(e: errors.APIError) -> LLMError:
    """Turn Google's error into ours. Only the status code goes in the message."""
    code = e.code
    if code == 429:
        return LLMError(
            "gemini rate limited (429)",
            kind="rate_limited",
            retryable=True,
            retry_after=_retry_after(e),
        )
    if code in _SERVER_ERRORS:
        return LLMError(f"gemini unavailable ({code})", kind="overloaded", retryable=True)
    if code in (401, 403):
        return LLMError(f"gemini auth failed ({code})", kind="auth", retryable=False)
    if code == 404:
        return LLMError("gemini model not found (404)", kind="model_not_found", retryable=False)
    return LLMError(f"gemini rejected the request ({code})", kind="bad_request", retryable=False)


def _token_counts(usage: types.GenerateContentResponseUsageMetadata | None) -> tuple[int, int]:
    """Input and output tokens as billed. Thinking tokens are billed as output."""
    if usage is None:
        return 0, 0
    output = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
    return usage.prompt_token_count or 0, output


class GeminiClient:
    def __init__(self, *, api_key: str, model: str, timeout_s: float, max_concurrent: int) -> None:
        self._client = genai.Client(api_key=api_key)
        self._model = model
        self._timeout_s = timeout_s
        # Client-side rate limit for this model, shared by every job in the process.
        self._limit = asyncio.Semaphore(max_concurrent)
        self.name = f"gemini:{model}"

    async def extract[T: BaseModel](
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        on_attempt: AttemptHook | None = None,
    ) -> LLMResult[T]:
        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=0,
            response_mime_type="application/json",
            response_json_schema=schema.model_json_schema(),  # strict structured output
        )
        started = time.perf_counter()
        tokens_in = tokens_out = 0
        try:
            try:
                async with self._limit, asyncio.timeout(self._timeout_s):
                    response = await self._client.aio.models.generate_content(
                        model=self._model, contents=prompt, config=config
                    )
            except TimeoutError as e:
                raise LLMError(
                    f"gemini timed out after {self._timeout_s:g}s", kind="timeout", retryable=True
                ) from e
            except errors.APIError as e:
                raise classify(e) from e
            except httpx.TransportError as e:  # connection reset, DNS, TLS...
                raise LLMError(
                    f"gemini network error ({type(e).__name__})", kind="network", retryable=True
                ) from e

            tokens_in, tokens_out = _token_counts(response.usage_metadata)
            data = parse_output(schema, response.text or "")
        except LLMError as e:
            await report_attempt(
                on_attempt,
                provider="gemini",
                model=self._model,
                started=started,
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                error=e,
            )
            raise

        latency_ms = await report_attempt(
            on_attempt,
            provider="gemini",
            model=self._model,
            started=started,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
        )
        return LLMResult(
            data=data,
            model=self._model,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            latency_ms=latency_ms,
        )
