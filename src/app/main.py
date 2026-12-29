from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import clients, documents, jobs
from app.config import Settings, get_settings
from app.llm.base import LLMClient
from app.llm.factory import make_llm
from app.llm.pricing import Price
from app.pipeline.jobs import JobRunner
from app.store import repo
from app.store.db import create_tables, make_engine, make_sessionmaker


def create_app(settings: Settings | None = None, llm: LLMClient | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        engine = make_engine(settings.database_url)
        await create_tables(engine)
        sessionmaker = make_sessionmaker(engine)
        async with sessionmaker() as session:
            await repo.fail_interrupted_jobs(session)
        app.state.sessionmaker = sessionmaker
        app.state.runner = JobRunner(
            sessionmaker=sessionmaker,
            llm=llm or make_llm(settings),
            upload_dir=settings.upload_dir,
            page_concurrency=settings.page_concurrency,
            prices={model: Price(*p) for model, p in settings.llm_prices.items()},
            max_cost_paise_per_document=settings.max_cost_paise_per_document,
        )
        yield
        await app.state.runner.shutdown()  # cancel running jobs before the DB goes away
        await engine.dispose()

    app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)
    app.state.settings = settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(clients.router)
    app.include_router(documents.router)
    app.include_router(jobs.router)

    return app


app = create_app()
