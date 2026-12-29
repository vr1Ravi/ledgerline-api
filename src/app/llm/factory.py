from app.config import Settings
from app.llm.base import LLMClient
from app.llm.gemini import GeminiClient
from app.llm.retry import ResilientLLM, RetryPolicy


def make_llm(settings: Settings) -> LLMClient:
    if settings.gemini_api_key is None:
        raise RuntimeError("LEDGER_GEMINI_API_KEY is not set")
    key = settings.gemini_api_key.get_secret_value()

    models = [settings.llm_model]
    if settings.llm_fallback_model:
        models.append(settings.llm_fallback_model)

    missing = [m for m in models if m not in settings.llm_prices]
    if missing:
        raise RuntimeError(f"LEDGER_LLM_PRICES has no price for: {', '.join(missing)}")

    chain: list[LLMClient] = [
        GeminiClient(
            api_key=key,
            model=model,
            timeout_s=settings.llm_timeout_s,
            max_concurrent=settings.llm_max_concurrent,
        )
        for model in models
    ]
    return ResilientLLM(chain, RetryPolicy(max_attempts=settings.llm_max_attempts))
