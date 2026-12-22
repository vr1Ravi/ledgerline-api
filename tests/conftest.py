from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from fake_llm import FakeLLM


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,  # don't read your real .env in tests
        upload_dir=tmp_path / "uploads",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        max_upload_mb=1,
        llm_prices={"fake": (100_000, 400_000)},  # Rs 1,000 / Rs 4,000 per million tokens
        max_cost_paise_per_document=1_000_000,  # high: only the cost tests hit the limit
    )


@pytest.fixture
def fake_llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def api(settings, fake_llm) -> Iterator[TestClient]:
    # "with" runs the lifespan. Passing llm= means tests never build a real Gemini client.
    with TestClient(create_app(settings, llm=fake_llm)) as c:
        yield c


@pytest.fixture
def client_id(api) -> str:
    r = api.post("/clients", json={"name": "Test Traders"})
    assert r.status_code == 201
    return r.json()["id"]
