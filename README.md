# Ledgerline API

FastAPI service that turns bank statements and GST invoices into a checked ledger.

## Setup

```bash
uv sync
cp .env.example .env
```

## Run

```bash
uv run fastapi dev src/app/main.py   # http://127.0.0.1:8000/docs
```

## Test and lint

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## Layout

```
src/app/
  domain/    business rules: money, dates, GSTIN, models (imports nothing else from app)
  pdf/       page text extraction, document type detection
  llm/       provider clients, retries, fallback, cost
  pipeline/  per-page extraction and repair
  store/     database
  api/       FastAPI routers
tests/       unit/ (domain), api/ (HTTP)
eval/        accuracy test set; real documents go in eval/private/ (gitignored)
```

## Limits

Starlette receives the whole upload before the size check runs, so production needs a proxy size limit.
There's no rate limit on unlock attempts.
An unencrypted copy of each unlocked PDF stays on disk.
A crafted PDF can make parsing very slow.
