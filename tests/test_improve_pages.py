"""The page on what loop suggests."""

from decimal import Decimal

from pages import data, key, words
from scripted import ScriptedModel
from test_asking import asker, make_agent, one_at_a_time  # noqa: F401
from test_custom import sql
from test_dreams import FROM, NOTE, WHY, dream, dreams, shared, suggestions, wrote  # noqa: F401  # noqa: F401
from test_dreams import make_worker as at_night
from test_ui import ALICE, BOB, as_admin, browser, enter, google  # noqa: F401

from loop_server.memory import Memory
from loop_server.roles import Roles


async def test_a_suggestion_is_approved_on_its_page(
    queue,
    settings,
    dreams,  # noqa: F811
    shared,  # noqa: F811
    browser,  # noqa: F811
):
    settings = settings.model_copy(update={"max_dream_usd": Decimal(50), "max_day_usd": 500})
    source = await wrote(queue, "a shorter list please", person=ALICE)
    [first] = await dream(queue, settings, dreams, shared, ("suggest_note", {"text": NOTE}))
    assert first.status == "waiting"

    await Roles(queue.pool).give(BOB, "builder", "test")
    await enter(browser, queue, BOB)
    page = await browser.get("/suggestions")
    assert NOTE not in words(page) and data(page)["findings"] == []
    # Someone else's, even with a key of their own.
    other = {"key": key(await browser.get("/agents")), "id": str(first.id)}
    page = await browser.post("/suggestions", data={**other, "answer": "approve"})
    assert page.status_code == 404

    await enter(browser, queue, ALICE)
    page = await browser.get("/suggestions")
    [shown] = data(page)["waiting"]
    assert NOTE in shown["shown"] and WHY in shown["why"]
    assert shown["link"] == f"/conversations/{source.thread_id}?run={source.id}"
    form = {"key": key(page), "id": str(first.id), "answer": "approve"}
    for wrong, status in (
        ({"key": "x"}, 403),
        ({"id": "x"}, 404),
        ({"id": str(source.id)}, 404),
        ({"answer": "maybe"}, 400),
    ):
        assert (await browser.post("/suggestions", data=form | wrong)).status_code == status
    assert await Memory(queue.pool).notes(ALICE) == []
    page = await browser.post("/suggestions", data=form)
    assert (page.status_code, page.headers["location"]) == (303, "/suggestions")
    assert data(await browser.get("/suggestions"))["decided"][0]["status"] == "approved"
    # A second answer changes nothing.
    await browser.post("/suggestions", data=form | {"answer": "decline"})
    worker = at_night(queue, settings, ScriptedModel(), shared)
    assert await worker.suggestions.save_next()
    page = await browser.get("/suggestions")
    assert data(page)["decided"][0]["status"] == "saved" and data(page)["waiting"] == []
    assert [note.text for note in await Memory(queue.pool).notes(ALICE)] == [NOTE]


async def test_declining_and_what_people_ran_into(
    queue,
    settings,
    dreams,  # noqa: F811
    shared,  # noqa: F811
    browser,  # noqa: F811
):
    settings = settings.model_copy(update={"max_dream_usd": Decimal(50), "max_day_usd": 500})
    await wrote(queue, "a shorter list please", person=ALICE)
    [one] = await dream(queue, settings, dreams, shared, ("suggest_note", {"text": NOTE}))
    await sql(
        queue,
        "insert into findings (id, run_id, call_id, about, text) "
        "values (gen_random_uuid(), %s, 'c', 'handbook', 'No <i>refunds</i> in it.')",
        one.run_id,
    )
    await as_admin(browser, queue)
    page = await browser.get("/suggestions")
    assert "No <i>refunds" in words(page) and "<i>refunds" not in page.text
    await browser.post(
        "/suggestions", data={"key": key(page), "id": str(one.id), "answer": "decline"}
    )
    assert data(await browser.get("/suggestions"))["decided"][0]["status"] == "declined"
    assert await Memory(queue.pool).notes(ALICE) == []
