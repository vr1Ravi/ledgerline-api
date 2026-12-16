from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,  # don't read your real .env in tests
        upload_dir=tmp_path / "uploads",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        max_upload_mb=1,
    )


@pytest.fixture
def api(settings) -> Iterator[TestClient]:
    # "with" runs the lifespan, which creates the tables.
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def client_id(api) -> str:
    r = api.post("/clients", json={"name": "Test Traders"})
    assert r.status_code == 201
    return r.json()["id"]
