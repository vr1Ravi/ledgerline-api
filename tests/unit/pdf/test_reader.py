import pytest

from app.pdf.reader import (
    PdfPasswordRequired,
    PdfUnreadable,
    PdfWrongPassword,
    read_pdf_info,
    save_decrypted,
)
from pdf_factory import BANK_TEXT, make_pdf


def write(tmp_path, data: bytes, name="doc.pdf"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_reads_page_count_and_text(tmp_path):
    path = write(tmp_path, make_pdf([BANK_TEXT, "page two", "page three"]))
    info = read_pdf_info(path)
    assert info.page_count == 3
    assert "Opening Balance" in info.sample_text
    assert "page three" not in info.sample_text  # only the first pages are sampled


def test_encrypted_without_password(tmp_path):
    path = write(tmp_path, make_pdf(["secret"], password="ABCD1234"))
    with pytest.raises(PdfPasswordRequired):
        read_pdf_info(path)


def test_encrypted_with_right_password(tmp_path):
    path = write(tmp_path, make_pdf(["secret"], password="ABCD1234"))
    assert read_pdf_info(path, "ABCD1234").page_count == 1


def test_encrypted_with_wrong_password(tmp_path):
    path = write(tmp_path, make_pdf(["secret"], password="ABCD1234"))
    with pytest.raises(PdfWrongPassword):
        read_pdf_info(path, "nope")


def test_empty_password_pdf_opens_without_asking(tmp_path):
    path = write(tmp_path, make_pdf(["owner-only lock"], password=""))
    assert read_pdf_info(path).page_count == 1


@pytest.mark.parametrize(
    "data",
    [b"%PDF-1.4\nthis is not really a pdf", b"%PDF-", make_pdf(["ok"])[:200]],
)
def test_damaged_pdf_is_unreadable(tmp_path, data):
    with pytest.raises(PdfUnreadable):
        read_pdf_info(write(tmp_path, data))


def test_save_decrypted_writes_an_open_copy(tmp_path):
    src = write(tmp_path, make_pdf([BANK_TEXT], password="ABCD1234"))
    dest = tmp_path / "open.pdf"
    info = save_decrypted(src, "ABCD1234", dest)
    assert info.page_count == 1
    assert read_pdf_info(dest).page_count == 1  # no password needed now
    assert list(tmp_path.glob("*.part")) == []


def test_save_decrypted_wrong_password_writes_nothing(tmp_path):
    src = write(tmp_path, make_pdf(["x"], password="ABCD1234"))
    dest = tmp_path / "open.pdf"
    with pytest.raises(PdfWrongPassword):
        save_decrypted(src, "nope", dest)
    assert not dest.exists()
    assert list(tmp_path.glob("*.part")) == []
