import hashlib
import io

import pytest

from app.store.files import UploadError, save_pdf

PDF = b"%PDF-1.4 tiny"


def run(tmp_path, data: bytes, max_bytes: int = 100):
    return save_pdf(io.BytesIO(data), tmp_path / "client", max_bytes)


def leftovers(tmp_path):
    return list(tmp_path.rglob("*.part"))


def test_saves_by_hash(tmp_path):
    saved = run(tmp_path, PDF)
    assert saved.sha256 == hashlib.sha256(PDF).hexdigest()
    assert saved.size_bytes == len(PDF)
    assert saved.path == tmp_path / "client" / f"{saved.sha256}.pdf"
    assert saved.path.read_bytes() == PDF


def test_exactly_at_limit(tmp_path):
    data = PDF + b"0" * (100 - len(PDF))
    assert run(tmp_path, data).size_bytes == 100


@pytest.mark.parametrize(
    ("data", "status"),
    [
        (PDF + b"0" * (101 - len(PDF)), 413),
        (b"hello, not a pdf", 415),
        (b"", 400),
    ],
)
def test_rejects_and_leaves_nothing(tmp_path, data, status):
    with pytest.raises(UploadError) as err:
        run(tmp_path, data)
    assert err.value.status_code == status
    assert leftovers(tmp_path) == []
    assert list((tmp_path / "client").glob("*.pdf")) == []


def test_over_limit_across_chunks(tmp_path, monkeypatch):
    # The limit must hold when the file arrives in many chunks, not just one.
    monkeypatch.setattr("app.store.files.CHUNK_SIZE", 8)
    with pytest.raises(UploadError) as err:
        run(tmp_path, PDF + b"0" * 200)
    assert err.value.status_code == 413
    assert leftovers(tmp_path) == []
