"""Run extraction jobs in the background, one asyncio task per job."""

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.llm.base import LLMClient, LLMError
from app.llm.schemas import LLMPage
from app.pdf.reader import PdfPasswordRequired, PdfUnreadable, extract_pages
from app.pipeline.prompts import STATEMENT_SYSTEM, statement_page_prompt
from app.store.files import readable_path
from app.store.tables import DocumentRow, JobPageRow, JobRow, utcnow

logger = logging.getLogger(__name__)


class JobRunner:
    def __init__(
        self,
        *,
        sessionmaker: async_sessionmaker[AsyncSession],
        llm: LLMClient,
        upload_dir: Path,
        page_concurrency: int,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._llm = llm
        self._upload_dir = upload_dir
        self._page_concurrency = page_concurrency
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}

    def start(self, job_id: uuid.UUID) -> None:
        task = asyncio.create_task(self._run(job_id), name=f"job-{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(job_id, None))

    async def shutdown(self) -> None:
        """Cancel every running job and wait for each to record that it stopped."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, job_id: uuid.UUID) -> None:
        try:
            await self._process(job_id)
        except asyncio.CancelledError:
            await self._finish(job_id, "failed", "cancelled")
            raise  # always re-raise CancelledError
        except Exception as e:
            logger.exception("job %s crashed", job_id)
            # TaskGroup wraps page crashes in an ExceptionGroup: report the real cause.
            cause = e.exceptions[0] if isinstance(e, ExceptionGroup) else e
            await self._finish(job_id, "failed", f"internal error: {type(cause).__name__}")

    async def _process(self, job_id: uuid.UUID) -> None:
        async with self._sessionmaker() as session:
            job = await session.get(JobRow, job_id)
            if job is None:
                return
            doc = await session.get(DocumentRow, job.document_id)
            if doc is None:
                await self._finish(job_id, "failed", "document was deleted")
                return
            path = readable_path(self._upload_dir, doc.client_id, doc.sha256)
            job.status = "running"
            job.started_at = utcnow()
            await session.commit()

        try:
            pages = await asyncio.to_thread(extract_pages, path)
        except (PdfUnreadable, PdfPasswordRequired):
            await self._finish(job_id, "failed", "PDF could not be read")
            return

        await self._update_job(job_id, pages_total=len(pages))

        semaphore = asyncio.Semaphore(self._page_concurrency)

        async with asyncio.TaskGroup() as tg:
            tasks = [
                tg.create_task(self._page(job_id, number, len(pages), text, semaphore))
                for number, text in enumerate(pages, start=1)
            ]

        failed = sum(1 for t in tasks if not t.result())
        error = f"{failed} of {len(pages)} pages failed" if failed else None
        await self._finish(job_id, "done", error)
        logger.info("job %s done pages=%d failed=%d", job_id, len(pages), failed)

    async def _page(
        self,
        job_id: uuid.UUID,
        number: int,
        page_count: int,
        text: str,
        semaphore: asyncio.Semaphore,
    ) -> bool:
        if not text.strip():
            await self._save_page(job_id, number, error="no text on this page (scanned?)")
            return False

        async with semaphore:
            try:
                result = await self._llm.generate(
                    system=STATEMENT_SYSTEM,
                    prompt=statement_page_prompt(number, page_count, text),
                )
            except LLMError as e:
                await self._save_page(job_id, number, error=str(e))
                return False

        try:
            page = LLMPage.model_validate_json(result.text)
        except ValidationError as e:
            # Don't store str(e): it quotes the model's output, which contains document text.
            await self._save_page(
                job_id, number, error=f"model returned invalid JSON ({e.error_count()} errors)"
            )
            return False

        await self._save_page(
            job_id,
            number,
            extraction=page.model_dump(),
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
        )
        return True

    async def _save_page(
        self,
        job_id: uuid.UUID,
        number: int,
        *,
        extraction: dict[str, Any] | None = None,
        error: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        ok = error is None
        async with self._sessionmaker() as session:
            session.add(
                JobPageRow(
                    job_id=job_id,
                    page_number=number,
                    status="done" if ok else "failed",
                    error=error,
                    extraction=extraction,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
            )
            # Increment in SQL, not in Python: pages finish concurrently, and
            # read-modify-write from several sessions would lose updates.
            counter = JobRow.pages_done if ok else JobRow.pages_failed
            await session.execute(
                update(JobRow).where(JobRow.id == job_id).values({counter: counter + 1})
            )
            await session.commit()

    async def _update_job(self, job_id: uuid.UUID, **values: Any) -> None:
        async with self._sessionmaker() as session:
            await session.execute(update(JobRow).where(JobRow.id == job_id).values(**values))
            await session.commit()

    async def _finish(self, job_id: uuid.UUID, status: str, error: str | None) -> None:
        await self._update_job(job_id, status=status, error=error, finished_at=utcnow())
