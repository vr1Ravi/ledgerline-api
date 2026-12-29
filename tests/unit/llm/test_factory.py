import pytest

from app.config import Settings
from app.llm.factory import make_llm
from app.llm.retry import ResilientLLM


def settings(**overrides) -> Settings:
    options = {
        "_env_file": None,
        "gemini_api_key": "test-key",
        "llm_model": "primary",
        "llm_fallback_model": "fallback",
        "llm_prices": {"primary": (1, 1), "fallback": (1, 1)},
    }
    return Settings(**(options | overrides))


def test_builds_a_chain_of_primary_then_fallback():
    llm = make_llm(settings())
    assert isinstance(llm, ResilientLLM)
    assert llm.name == "gemini:primary -> gemini:fallback"


def test_no_fallback_configured():
    assert make_llm(settings(llm_fallback_model=None)).name == "gemini:primary"


def test_refuses_to_start_without_a_price():
    with pytest.raises(RuntimeError, match="fallback"):
        make_llm(settings(llm_prices={"primary": (1, 1)}))


def test_refuses_to_start_without_a_key():
    with pytest.raises(RuntimeError, match="KEY"):
        make_llm(settings(gemini_api_key=None))
