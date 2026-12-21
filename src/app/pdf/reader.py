"""Open PDFs safely. Blocking: call these with asyncio.to_thread."""

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader, PdfWriter

SAMPLE_PAGES = 2  # enough text to detect the document type


class PdfPasswordRequired(Exception):
    """The PDF is encrypted and opens only with a password."""


class PdfWrongPassword(Exception):
    """A password was given and it didn't open the PDF."""


class PdfUnreadable(Exception):
    """Starts with %PDF- but pypdf can't parse it (corrupt or truncated)."""


@dataclass(frozen=True)
class PdfInfo:
    page_count: int
    sample_text: str


def _open(path: Path, password: str | None) -> PdfReader:
    reader = PdfReader(path)
    if reader.is_encrypted:
        # Many "protected" PDFs open with an empty password: try that first.
        if password is None:
            if not reader.decrypt(""):
                raise PdfPasswordRequired
        elif not reader.decrypt(password):
            raise PdfWrongPassword
    return reader


def read_pdf_info(path: Path, password: str | None = None) -> PdfInfo:
    try:
        reader = _open(path, password)
        page_count = len(reader.pages)
        sample = [
            reader.pages[i].extract_text() or "" for i in range(min(SAMPLE_PAGES, page_count))
        ]
    except (PdfPasswordRequired, PdfWrongPassword):
        raise
    except Exception as e:  # untrusted input: pypdf can raise many error types
        raise PdfUnreadable(str(e)) from e

    if page_count == 0:
        raise PdfUnreadable("PDF has no pages")
    return PdfInfo(page_count=page_count, sample_text="\n".join(sample))


def save_decrypted(src: Path, password: str, dest: Path) -> PdfInfo:
    """Check the password, then write an unencrypted copy to dest."""
    info = read_pdf_info(src, password)  # raises PdfWrongPassword

    writer = PdfWriter(clone_from=_open(src, password))
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, suffix=".part")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            writer.write(out)
        os.replace(tmp_path, dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return info


def extract_pages(path: Path) -> list[str]:
    """Text of every page, in order. Blocking: call with asyncio.to_thread."""
    try:
        reader = _open(path, None)
        # layout mode keeps columns lined up, so "Withdrawal" vs "Deposit" survives.
        return [page.extract_text(extraction_mode="layout") or "" for page in reader.pages]
    except PdfPasswordRequired:
        raise
    except Exception as e:
        raise PdfUnreadable(str(e)) from e
