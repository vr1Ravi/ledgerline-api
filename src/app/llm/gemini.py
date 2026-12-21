import httpx
from google import genai
from google.genai import errors, types

from app.llm.base import LLMError, LLMResult


class GeminiClient:
    def __init__(self, *, api_key: str, model: str) -> None:
        self._client = genai.Client(api_key=api_key)
        self._model = model

    async def generate(self, *, system: str, prompt: str) -> LLMResult:
        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=0,
            response_mime_type="application/json",
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=self._model, contents=prompt, config=config
            )

        except errors.APIError as e:
            raise LLMError(f"gemini API error {e.code}") from e
        except httpx.HTTPError as e:
            raise LLMError(f"gemini network error: {type(e).__name__}") from e

        usage = response.usage_metadata
        return LLMResult(
            text=response.text or "",
            model=self._model,
            input_tokens=(usage.prompt_token_count or 0) if usage else 0,
            output_tokens=(usage.candidates_token_count or 0) if usage else 0,
        )
