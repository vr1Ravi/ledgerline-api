"""A scripted stand-in for the LLM, used only in tests. Not part of the app."""

import asyncio
from collections.abc import Callable

from app.llm.base import LLMResult

Responder = Callable[[str], str | Exception]


def _empty_page(_prompt: str) -> str:
    return '{"opening_balance": null, "closing_balance": null, "rows": []}'


class FakeLLM:
    """A scripted LLM for tests and offline development. Costs nothing, never flaky.

    respond(prompt) returns the reply text, or an Exception to raise.
    It also records what happened, so tests can check concurrency.
    """

    def __init__(self, respond: Responder = _empty_page, delay: float = 0.0) -> None:
        self.respond = respond
        self.delay = delay
        self.calls: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def generate(self, *, system: str, prompt: str) -> LLMResult:
        self.calls.append(prompt)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay)
            reply = self.respond(prompt)
            if isinstance(reply, Exception):
                raise reply
            return LLMResult(
                text=reply,
                model="fake",
                input_tokens=len(prompt) // 4,
                output_tokens=len(reply) // 4,
            )
        finally:
            self.in_flight -= 1
