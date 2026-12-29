import asyncio

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.llm.pricing import Price, cost_paise
from app.llm.retry import ResilientLLM, RetryPolicy
from app.main import create_app
from app.store.db import make_engine, make_sessionmaker
from app.store.tables import LLMCallRow
from fake_llm import FakeLLM, overloaded
from job_helpers import answer_for, is_repair, page_number, printed_rows, reply, start, upload
from job_helpers import wait_for_job as wait

PRICE = Price(100_000, 400_000)  # matches conftest


def calls(settings) -> list[LLMCallRow]:
    async def load():
        engine = make_engine(settings.database_url)
        async with make_sessionmaker(engine)() as session:
            rows = list(await session.scalars(select(LLMCallRow)))
        await engine.dispose()
        return rows

    return asyncio.run(load())


def new_client(api) -> str:
    return api.post("/clients", json={"name": "Mehta Fresh Foods"}).json()["id"]


# --- every call is recorded


def test_one_row_per_page_with_tokens_and_cost(api, client_id, fake_llm, settings):
    fake_llm.respond = answer_for
    doc = upload(api, client_id)
    job = wait(api, start(api, doc["id"]).json()["id"])

    rows = sorted(calls(settings), key=lambda r: r.page_number)
    assert [r.page_number for r in rows] == [1, 2, 3]
    for r in rows:
        assert (r.provider, r.model, r.attempt, r.status) == ("fake", "fake", 1, "ok")
        assert r.input_tokens > 0 and r.output_tokens > 0
        assert r.cost_paise == cost_paise(PRICE, r.input_tokens, r.output_tokens)
        assert str(r.job_id) == job["id"] and str(r.client_id) == client_id
    assert job["cost_paise"] == sum(r.cost_paise for r in rows)


def test_the_repair_round_is_a_second_call(api, client_id, fake_llm, settings):
    def misread_page_2_once(prompt):
        rows = printed_rows(page_number(prompt))
        if page_number(prompt) == 2 and not is_repair(prompt):
            rows[4]["balance"] = "1,00,000.00"
        return reply(rows)

    fake_llm.respond = misread_page_2_once
    doc = upload(api, client_id)
    wait(api, start(api, doc["id"]).json()["id"])
    assert sorted(r.page_number for r in calls(settings)) == [1, 2, 2, 3]


def test_retries_and_fallback_are_all_recorded(settings):
    primary = FakeLLM(lambda _p: overloaded(), name="primary")
    fallback = FakeLLM(answer_for, name="fallback")

    async def no_wait(_seconds):
        pass

    llm = ResilientLLM([primary, fallback], RetryPolicy(max_attempts=2), sleep=no_wait)
    with TestClient(create_app(settings, llm=llm)) as api:
        doc = upload(api, new_client(api))
        job = wait(api, start(api, doc["id"]).json()["id"])
    assert job["status"] == "done"

    page1 = sorted(
        ((r.model, r.attempt, r.status) for r in calls(settings) if r.page_number == 1),
        key=lambda t: (t[0] != "primary", t[1]),
    )
    assert page1 == [("primary", 1, "error"), ("primary", 2, "error"), ("fallback", 1, "ok")]
    # failed calls are recorded but cost nothing: no tokens were used
    assert all(r.cost_paise == 0 for r in calls(settings) if r.status == "error")


# --- the cost limit


def tight(settings, limit):
    return settings.model_copy(update={"max_cost_paise_per_document": limit})


def test_limit_stops_the_job(settings):
    llm = FakeLLM(answer_for)
    one_at_a_time = tight(settings, 1).model_copy(update={"page_concurrency": 1})  # 1 paisa
    with TestClient(create_app(one_at_a_time, llm=llm)) as api:
        doc = upload(api, new_client(api))
        job = wait(api, start(api, doc["id"]).json()["id"])
    assert job["status"] == "failed"
    assert job["error"].startswith("cost limit reached: spent Rs ")
    assert job["error"].endswith("of Rs 0.01")
    assert len(llm.calls) == 1  # page 1 spent the budget; page 2 was never sent


def test_pages_already_in_flight_can_overshoot_the_limit(settings):
    # The check happens BEFORE a call. With 3 pages in flight at once, all 3 pass the
    # check before any has spent. Known and accepted: the overshoot is at most
    # page_concurrency calls, and nothing new starts afterwards.
    llm = FakeLLM(answer_for)
    with TestClient(create_app(tight(settings, 1), llm=llm)) as api:
        doc = upload(api, new_client(api))
        wait(api, start(api, doc["id"]).json()["id"])
    assert len(llm.calls) <= settings.page_concurrency


def test_spending_carries_over_to_the_next_job_on_the_same_document(settings):
    with TestClient(create_app(settings, llm=FakeLLM(answer_for))) as api:
        doc = upload(api, new_client(api))
        first = wait(api, start(api, doc["id"]).json()["id"])
    assert first["status"] == "done"

    # Same database, limit now below what the first job already spent.
    llm = FakeLLM(answer_for)
    with TestClient(create_app(tight(settings, first["cost_paise"]), llm=llm)) as api:
        second = wait(api, start(api, doc["id"]).json()["id"])
    assert second["status"] == "failed"
    assert second["error"].startswith("cost limit reached")
    assert llm.calls == []  # refused before spending anything


def test_retries_stop_once_over_the_limit(settings):
    # Every call fails but costs money (invalid JSON is billed): must not retry forever.
    expensive_nonsense = FakeLLM(lambda p: '{"rows": "not a list"}' + " " * 4000)

    async def no_wait(_seconds):
        pass

    llm = ResilientLLM([expensive_nonsense], RetryPolicy(max_attempts=4), sleep=no_wait)
    with TestClient(create_app(tight(settings, 50), llm=llm)) as api:
        doc = upload(api, new_client(api))
        job = wait(api, start(api, doc["id"]).json()["id"])
    assert job["status"] == "failed"
    assert job["error"].startswith("cost limit reached")


# --- usage report


def test_usage_for_the_month(api, client_id, fake_llm, settings):
    fake_llm.respond = answer_for
    doc = upload(api, client_id)
    job = wait(api, start(api, doc["id"]).json()["id"])
    month = calls(settings)[0].created_at.strftime("%Y-%m")

    usage = api.get(f"/clients/{client_id}/usage", params={"month": month}).json()
    assert usage["month"] == month
    assert usage["calls"] == 3
    assert usage["failed_calls"] == 0
    assert usage["cost_paise"] == job["cost_paise"]
    assert usage["by_model"] == [
        {
            "model": "fake",
            "calls": 3,
            "failed_calls": 0,
            "input_tokens": usage["input_tokens"],
            "output_tokens": usage["output_tokens"],
            "cost_paise": usage["cost_paise"],
        }
    ]


def test_usage_defaults_to_this_month(api, client_id, fake_llm):
    fake_llm.respond = answer_for
    doc = upload(api, client_id)
    wait(api, start(api, doc["id"]).json()["id"])
    assert api.get(f"/clients/{client_id}/usage").json()["calls"] == 3


def test_usage_for_a_month_with_nothing(api, client_id):
    usage = api.get(f"/clients/{client_id}/usage", params={"month": "2020-01"}).json()
    assert (usage["calls"], usage["cost_paise"], usage["by_model"]) == (0, 0, [])


def test_usage_is_per_client(api, client_id, fake_llm):
    fake_llm.respond = answer_for
    doc = upload(api, client_id)
    wait(api, start(api, doc["id"]).json()["id"])
    assert api.get(f"/clients/{new_client(api)}/usage").json()["calls"] == 0


def test_december_rolls_over_to_january(api, client_id):
    assert api.get(f"/clients/{client_id}/usage", params={"month": "2026-12"}).status_code == 200


def test_bad_month(api, client_id):
    for month in ["2026-13", "2026-1", "26-12", "december"]:
        r = api.get(f"/clients/{client_id}/usage", params={"month": month})
        assert r.status_code == 422, month


def test_usage_unknown_client(api):
    assert api.get("/clients/00000000-0000-0000-0000-000000000000/usage").status_code == 404
