from app.config import Settings
from app.llm.base import LLMClient
from app.llm.gemini import GeminiClient


def make_llm(settings: Settings) -> LLMClient:
    if settings.llm_provider == "gemini":
        if settings.gemini_api_key is None:
            raise RuntimeError("LEDGER_GEMINI_API_KEY must be set when LEDGER_LLM_PROVIDER=gemini")
        return GeminiClient(
            api_key=settings.gemini_api_key.get_secret_value(), model=settings.llm_model
        )
