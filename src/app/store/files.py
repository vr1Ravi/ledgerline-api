import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

CHUNK_SIZE = 1024 * 1024
PDF_MAGIC = b"%PDF-"


class UploadError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class SavedFile:
    sha256: str
    size_bytes: int
    path: Path


def stored_path(upload_dir: Path, client_id: UUID, sha256: str, *, decrypted: bool = False) -> Path:
    """The only place a stored file's path is built: from a UUID and a hash, never user input."""
    suffix = ".decrypted.pdf" if decrypted else ".pdf"
    return upload_dir / str(client_id) / f"{sha256}{suffix}"


def readable_path(upload_dir: Path, client_id: UUID, sha256: str) -> Path:
    """The decrypted copy if the document was unlocked, otherwise the original."""
    decrypted = stored_path(upload_dir, client_id, sha256, decrypted=True)
    return decrypted if decrypted.exists() else stored_path(upload_dir, client_id, sha256)


def save_pdf(src: BinaryIO, client_dir: Path, max_bytes: int) -> SavedFile:
    """Stream src to client_dir/{sha256}.pdf. Blocking: call it with asyncio.to_thread."""

    client_dir.mkdir(parents=True, exist_ok=True)
    src.seek(0)
    hasher = hashlib.sha256()
    size = 0

    fd, tmp_name = tempfile.mkstemp(dir=client_dir, suffix=".part")
    tmp_path = Path(tmp_name)

    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := src.read(CHUNK_SIZE):
                if size == 0 and not chunk.startswith(PDF_MAGIC):
                    raise UploadError(415, "File is not a PDF")
                size += len(chunk)
                if size > max_bytes:
                    raise UploadError(413, f"File is larger than {max_bytes} bytes")
                hasher.update(chunk)
                out.write(chunk)

        if size == 0:
            raise UploadError(400, "File is empty")

        digest = hasher.hexdigest()
        final_path = client_dir / f"{digest}.pdf"
        os.replace(tmp_path, final_path)
        return SavedFile(sha256=digest, size_bytes=size, path=final_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
