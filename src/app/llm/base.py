"""What the pipeline needs from any LLM provider. Nothing provider-specific here."""

from dataclasses import dataclass
from typing import Protocol


class LLMError(Exception):
    """The provider call failed. The message must never contain document text."""


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


class LLMClient(Protocol):
    async def generate(self, *, system: str, prompt: str) -> LLMResult: ...
