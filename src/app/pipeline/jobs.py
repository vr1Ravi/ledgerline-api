"""Run extraction jobs in the background, one asyncio task per job."""

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.money import format_inr
from app.llm.base import Attempt, LLMClient, LLMError
from app.llm.pricing import Budget, BudgetExceeded, Price, cost_paise
from app.llm.schemas import LLMInvoice, LLMPage
from app.pdf.detect import DocType
from app.pdf.reader import PdfPasswordRequired, PdfUnreadable, extract_pages
from app.pipeline.checks import Issue, check_continuity, check_page
from app.pipeline.convert import ConversionError, ConvertedPage, convert_page
from app.pipeline.invoice import (
    ConvertedInvoice,
    build_invoice_result,
    check_invoice,
    convert_invoice,
)
from app.pipeline.prompts import (
    INVOICE_SYSTEM,
    STATEMENT_SYSTEM,
    invoice_prompt,
    invoice_repair_prompt,
    statement_page_prompt,
    statement_repair_prompt,
)
from app.pipeline.results import add_issues, build_result
from app.store import repo
from app.store.files import readable_path
from app.store.tables import DocumentRow, JobPageRow, JobRow, LLMCallRow, utcnow

logger = logging.getLogger(__name__)


MAX_EXTRACTIONS = 2  # the first read, plus one repair with the specific problems
MAX_INVOICE_PAGES = 5  # an invoice is read in one call: longer ones need a different approach


@dataclass(frozen=True)
class JobContext:
    """What every page task of one job needs to know to record and limit its spending."""

    job_id: uuid.UUID
    document_id: uuid.UUID
    client_id: uuid.UUID
    budget: Budget


@dataclass(frozen=True)
class Extraction[C]:
    """The outcome of reading one unit: a statement page, or a whole invoice."""

    best: tuple[C, list[Issue]] | None  # the read with the fewest issues; None = never converted
    raw: dict[str, Any] | None  # the last raw LLM answer, kept for debugging
    attempts: int
    tokens: tuple[int, int]
    problems: list[str]  # what was wrong with the last read
    error: str | None = None  # the LLM call itself failed, after retries and fallback


class JobRunner:
    def __init__(
        self,
        *,
        sessionmaker: async_sessionmaker[AsyncSession],
        llm: LLMClient,
        upload_dir: Path,
        page_concurrency: int,
        prices: dict[str, Price] | None = None,
        max_cost_paise_per_document: int = 2000,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._llm = llm
        self._upload_dir = upload_dir
        self._page_concurrency = page_concurrency
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._prices = prices or {}
        self._max_cost = max_cost_paise_per_document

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
            doc_type = doc.doc_type
            ctx = JobContext(
                job_id=job_id,
                document_id=doc.id,
                client_id=doc.client_id,
                budget=Budget(self._max_cost, await repo.document_cost(session, doc.id)),
            )
            job.status = "running"
            job.started_at = utcnow()
            await session.commit()

        try:
            ctx.budget.check()
        except BudgetExceeded as e:
            await self._finish(job_id, "failed", _limit_message(e))
            return

        try:
            pages = await asyncio.to_thread(extract_pages, path)
        except (PdfUnreadable, PdfPasswordRequired):
            await self._finish(job_id, "failed", "PDF could not be read")
            return

        if doc_type == DocType.GST_INVOICE:
            await self._invoice(ctx, pages)
            return

        await self._update_job(job_id, pages_total=len(pages))

        semaphore = asyncio.Semaphore(self._page_concurrency)
        limit_hit: BudgetExceeded | None = None

        try:
            async with asyncio.TaskGroup() as tg:
                tasks = [
                    tg.create_task(self._page(ctx, number, len(pages), text, semaphore))
                    for number, text in enumerate(pages, start=1)
                ]
        except* BudgetExceeded as group:
            limit_hit = group.exceptions[0]

        if limit_hit is not None:
            await self._finish(job_id, "failed", _limit_message(limit_hit))
            return

        pages_out = [t.result() for t in tasks]  # ConvertedPage, or None if the page failed

        # Pages ran in parallel, so "does page n start where page n-1 ended?" waits till now.
        for number, issues in check_continuity(pages_out).items():
            await self._add_page_issues(job_id, number, issues)

        failed = sum(1 for p in pages_out if p is None)
        error = f"{failed} of {len(pages)} pages failed" if failed else None
        await self._finish(job_id, "done", error)
        logger.info("job %s done pages=%d failed=%d", job_id, len(pages), failed)

    async def _page(
        self,
        ctx: JobContext,
        number: int,
        page_count: int,
        text: str,
        semaphore: asyncio.Semaphore,
    ) -> ConvertedPage | None:
        """Extract, convert and check one statement page. None = failed."""
        if not text.strip():
            await self._save_page(
                ctx.job_id, number, "failed", error="no text on this page (scanned?)"
            )
            return None

        def prompt(problems: list[str]) -> str:
            if problems:
                return statement_repair_prompt(number, page_count, text, problems)
            return statement_page_prompt(number, page_count, text)

        extraction = await self._extract_checked(
            ctx,
            number,
            semaphore,
            system=STATEMENT_SYSTEM,
            schema=LLMPage,
            prompt=prompt,
            convert=convert_page,
            check=check_page,
        )
        return await self._save_outcome(ctx.job_id, number, extraction, build_result)

    async def _invoice(self, ctx: JobContext, pages: list[str]) -> None:
        """An invoice is short: read all its pages in one call, stored as page 1."""
        if len(pages) > MAX_INVOICE_PAGES:
            await self._finish(
                ctx.job_id,
                "failed",
                f"invoice has {len(pages)} pages; at most {MAX_INVOICE_PAGES} are supported",
            )
            return
        if not any(p.strip() for p in pages):
            await self._finish(ctx.job_id, "failed", "no text in this PDF (scanned?)")
            return

        text = "\n\n".join(pages)
        await self._update_job(ctx.job_id, pages_total=1)

        def prompt(problems: list[str]) -> str:
            if problems:
                return invoice_repair_prompt(len(pages), text, problems)
            return invoice_prompt(len(pages), text)

        try:
            extraction = await self._extract_checked(
                ctx,
                1,
                asyncio.Semaphore(1),
                system=INVOICE_SYSTEM,
                schema=LLMInvoice,
                prompt=prompt,
                convert=convert_invoice,
                check=check_invoice,
            )
        except BudgetExceeded as e:
            await self._finish(ctx.job_id, "failed", _limit_message(e))
            return

        invoice: ConvertedInvoice | None = await self._save_outcome(
            ctx.job_id, 1, extraction, build_invoice_result
        )
        if invoice is None:
            await self._finish(ctx.job_id, "failed", "the invoice could not be read")
        else:
            await self._finish(ctx.job_id, "done", None)
        logger.info("job %s invoice done ok=%s", ctx.job_id, invoice is not None)

    async def _extract_checked[S: BaseModel, C](
        self,
        ctx: JobContext,
        number: int,
        semaphore: asyncio.Semaphore,
        *,
        system: str,
        schema: type[S],
        prompt: Callable[[list[str]], str],
        convert: Callable[[S], C],
        check: Callable[[C], list[Issue]],
    ) -> Extraction[C]:
        """Read, convert and check, with one repair round. Shared by statements and invoices.

        prompt(problems) builds the prompt: problems is [] for the first read, and lists
        what failed for the repair read.
        """
        problems: list[str] = []
        best: tuple[C, list[Issue]] | None = None
        raw: dict[str, Any] | None = None
        tokens_in = tokens_out = 0
        attempt = 0

        while attempt < MAX_EXTRACTIONS:
            attempt += 1
            async with semaphore:
                # Check AFTER getting a slot: while this one waited, others may have spent.
                ctx.budget.check()
                try:
                    result = await self._llm.extract(
                        system=system,
                        prompt=prompt(problems),
                        schema=schema,
                        on_attempt=self._recorder(ctx, number),
                    )
                except LLMError as e:
                    if best is not None:
                        break  # the repair call failed: keep the first read, flagged
                    return Extraction(
                        None, raw, attempt, (tokens_in, tokens_out), problems, error=str(e)
                    )
            tokens_in += result.input_tokens
            tokens_out += result.output_tokens
            raw = result.data.model_dump()

            try:
                converted = convert(result.data)
            except ConversionError as e:
                problems = e.problems  # ask again, listing the values that couldn't be read
                continue

            issues = check(converted)
            # Keep the better of the two reads: the one with fewer issues.
            if best is None or len(issues) < len(best[1]):
                best = (converted, issues)
            if not issues:
                break
            problems = [i.message for i in issues]

        return Extraction(best, raw, attempt, (tokens_in, tokens_out), problems)

    async def _save_outcome[C](
        self,
        job_id: uuid.UUID,
        number: int,
        extraction: Extraction[C],
        build: Callable[[C, list[Issue]], dict[str, Any]],
    ) -> C | None:
        """Store one unit's outcome. Returns the converted value, or None if it failed."""
        ex = extraction
        if ex.best is None:
            error = (
                ex.error or f"could not read {len(ex.problems)} values after {ex.attempts} tries"
            )
            await self._save_page(
                job_id,
                number,
                "failed",
                error=error,
                raw=ex.raw,
                attempts=ex.attempts,
                tokens=ex.tokens,
            )
            return None

        converted, issues = ex.best
        await self._save_page(
            job_id,
            number,
            "needs_review" if issues else "done",
            raw=ex.raw,
            result=build(converted, issues),
            attempts=ex.attempts,
            tokens=ex.tokens,
        )
        return converted

    def _recorder(self, ctx: JobContext, number: int):
        """The hook the LLM layer calls after every provider call, retries included."""

        async def record(attempt: Attempt) -> None:
            price = self._prices.get(attempt.model)
            cost = cost_paise(price, attempt.input_tokens, attempt.output_tokens)
            async with self._sessionmaker() as session:
                session.add(
                    LLMCallRow(
                        client_id=ctx.client_id,
                        document_id=ctx.document_id,
                        job_id=ctx.job_id,
                        page_number=number,
                        provider=attempt.provider,
                        model=attempt.model,
                        attempt=attempt.attempt,
                        status=attempt.status,
                        error_kind=attempt.error_kind,
                        input_tokens=attempt.input_tokens,
                        output_tokens=attempt.output_tokens,
                        cost_paise=cost,
                        latency_ms=attempt.latency_ms,
                    )
                )
                await session.commit()
            ctx.budget.add(cost)
            if attempt.status == "error":
                ctx.budget.check()

        return record

    async def _save_page(
        self,
        job_id: uuid.UUID,
        number: int,
        status: str,
        *,
        error: str | None = None,
        raw: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        attempts: int = 0,
        tokens: tuple[int, int] = (0, 0),
    ) -> None:
        async with self._sessionmaker() as session:
            session.add(
                JobPageRow(
                    job_id=job_id,
                    page_number=number,
                    status=status,
                    error=error,
                    attempts=attempts,
                    extraction=raw,
                    result=result,
                    input_tokens=tokens[0],
                    output_tokens=tokens[1],
                )
            )
            # Increment in SQL, not in Python: pages finish concurrently, and
            # read-modify-write from several sessions would lose updates.
            counter = JobRow.pages_failed if status == "failed" else JobRow.pages_done
            await session.execute(
                update(JobRow).where(JobRow.id == job_id).values({counter: counter + 1})
            )
            await session.commit()

    async def _add_page_issues(self, job_id: uuid.UUID, number: int, issues: list[Issue]) -> None:
        async with self._sessionmaker() as session:
            page = await session.scalar(
                select(JobPageRow).where(
                    JobPageRow.job_id == job_id, JobPageRow.page_number == number
                )
            )
            if page is None or page.result is None:
                return
            page.result = add_issues(page.result, issues)
            page.status = "needs_review"
            await session.commit()

    async def _update_job(self, job_id: uuid.UUID, **values: Any) -> None:
        async with self._sessionmaker() as session:
            await session.execute(update(JobRow).where(JobRow.id == job_id).values(**values))
            await session.commit()

    async def _finish(self, job_id: uuid.UUID, status: str, error: str | None) -> None:
        await self._update_job(job_id, status=status, error=error, finished_at=utcnow())


def _limit_message(e: BudgetExceeded) -> str:
    return f"cost limit reached: spent Rs {format_inr(e.spent)} of Rs {format_inr(e.limit)}"
