"""loop's pages: who gets in, what they see, and whether it is what happened."""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from langchain_core.tools import tool
from scripted import ScriptedModel
from test_asking import asker, make_agent, one_at_a_time  # noqa: F401
from test_asking import make_worker as with_agents
from test_custom import sql
from test_email import EMAIL, FakeMailbox, finish_with
from test_guard import make_worker, waiting
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import leavers
from loop_server.api import create_app
from loop_server.config import ApiSettings
from loop_server.custom import CustomAgents
from loop_server.db import log_event
from loop_server.email import EmailWatcher
from loop_server.guard import Access
from loop_server.memory import DREAMER
from loop_server.retention import delete_old
from loop_server.roles import Roles
from loop_server.traces import Clock, worked
from loop_server.visits import Visits

ALICE, BOB = "alice@acme.test", "bob@acme.test"
LIST = "/pages/conversations"


@pytest_asyncio.fixture
async def browser(queue, database_url):
    app = create_app(ApiSettings(database_url=database_url, api_key="k" * 16))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url="http://127.0.0.1:8000") as client,
    ):
        yield client


async def enter(browser, queue, person, timezone="UTC"):
    browser.cookies.clear()
    path = await Visits(queue.pool).start_link(person, timezone)
    link = path.partition("=")[2]
    return await browser.post("/pages/open", data={"link": link})


async def as_admin(browser, queue):
    await Roles(queue.pool).give(ALICE, "admin", "test")
    await enter(browser, queue, ALICE)


def names(page):
    """The steps of a conversation, in their order."""
    return re.findall(r'<span class="what"[^>]*>([^<]*)<', page.text)


async def show(browser, shown, **query):
    return await browser.get(f"{LIST}/{shown.thread_id}", params=query)


async def test_a_link_from_slack_lets_only_that_person_in_and_only_once(
    queue,
    slack,  # noqa: F811
    browser,
):
    await slack.event("UBOB", "<@UBOT> dashboard", "C1", ts="5.0")
    [text] = await slack.said("UBOB")
    assert "/pages/open" not in str(slack.texts("C1"))
    path = re.search(r"<http://127\.0\.0\.1:8000(/pages/open\?link=[^|]+)\|", text)[1]
    # Looking at the link does not use it up, as programs do that too.
    for _ in range(2):
        page = await browser.get(path)
        assert page.status_code == 200 and BOB in page.text
    assert not browser.cookies and (await browser.get(LIST)).status_code == 401

    link = {"link": path.partition("=")[2]}
    entered = await browser.post("/pages/open", data=link)
    assert (entered.status_code, entered.headers["location"]) == (303, LIST)
    kept = entered.headers["set-cookie"].lower()
    assert "httponly" in kept and "samesite=lax" in kept
    page = await browser.get(LIST)
    assert page.status_code == 200 and BOB in page.text
    assert "script" not in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    assert (await browser.post("/pages/open", data=link)).status_code == 400

    secret = dict(browser.cookies)
    assert (await browser.post("/pages/leave")).status_code == 200
    assert (await browser.get(LIST, cookies=secret)).status_code == 401


async def test_links_and_visits_end(queue, browser):
    path = await Visits(queue.pool).start_link(BOB)
    await sql(queue, "update page_links set expires_at = now()")
    assert (await browser.get(path)).status_code == 400
    await enter(browser, queue, BOB)
    await sql(queue, "update page_visits set expires_at = now()")
    assert (await browser.get(LIST)).status_code == 401
    await enter(browser, queue, BOB)
    assert BOB in await leavers.people(queue.pool)
    await leavers.end_all(queue.pool, BOB)
    assert (await browser.get(LIST)).status_code == 401


async def test_the_cookie_only_goes_over_https_on_a_real_server(queue, database_url):
    url = "https://loop.acme.test"
    app = create_app(ApiSettings(database_url=database_url, api_key="k" * 16, public_url=url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url=url) as client,
    ):
        entered = await enter(client, queue, BOB)
        kept = entered.headers["set-cookie"]
        assert kept.startswith("__Host-loop_visit=") and "Secure" in kept and "Path=/;" in kept
        assert (await client.get(LIST)).status_code == 200


async def test_admins_see_everything_and_others_only_their_own(queue, settings, browser):
    a = await queue.enqueue("Alice's question", requested_by=ALICE)
    b = await queue.enqueue("Bob's question", requested_by=BOB)
    shared = await queue.enqueue("Alice in a thread", b.thread_id, requested_by=ALICE)
    api = await queue.enqueue("From a program")
    async with serving(make_worker(queue, settings, [], [], {})):
        await finish(queue, a, b, shared, api)
    # What loop does for itself is for nobody.
    await queue.enqueue("Notes of Bob", requested_by=BOB, agent=DREAMER)

    await enter(browser, queue, BOB)
    page = (await browser.get(LIST)).text
    assert "Bob&#39;s question" in page and "Alice&#39;s" not in page and "program" not in page
    page = (await show(browser, b)).text
    assert "answer 1: Bob&#39;s question" in page and "Alice in a thread" not in page
    for run in (a, api):
        assert (await show(browser, run)).status_code == 404
    # Nor by naming the run of someone else in a conversation of their own.
    assert "Alice in a thread" not in (await show(browser, b, run=shared.id)).text
    assert (await browser.get(f"{LIST}/{uuid4()}")).status_code == 404
    assert (await browser.get(f"{LIST}/nonsense")).status_code == 404

    await as_admin(browser, queue)
    page = (await browser.get(LIST)).text
    assert "Alice&#39;s question" in page and "From a program" in page
    # The conversation that both wrote in is there once, with its newest message.
    assert "Alice in a thread" in page and "Bob&#39;s question" not in page
    assert "Notes of Bob" not in page
    page = (await show(browser, b)).text
    assert "Bob&#39;s question" in page and "Alice in a thread" in page

    # Losing the role counts at once.
    await Roles(queue.pool).give(ALICE, "member", "test")
    assert (await show(browser, api)).status_code == 404


async def test_filters_and_older_pages(queue, browser, monkeypatch):
    monkeypatch.setattr("loop_server.traces.PAGE", 2)
    runs = [await queue.enqueue(f"message {i}", requested_by=ALICE) for i in range(3)]
    await sql(
        queue, "update runs set status = 'failed', finished_at = now() where id = %s", runs[0].id
    )
    bobs = await queue.enqueue("wants a yes", requested_by=BOB)
    await queue.propose_action(bobs.id, "call-1", "send", {"to": "x"})
    await as_admin(browser, queue)

    async def titles(**query):
        page = await browser.get(LIST, params=query)
        assert page.status_code == 200
        return re.findall(r'<a href="/pages/conversations/[^"]+">([^<]*)<', page.text), page.text

    first, page = await titles()
    assert first == ["wants a yes", "message 2"]
    older = re.search(r'before=(\d+)">Older', page)[1]
    second, page = await titles(before=older)
    assert second == ["message 1", "message 0"] and "Older" not in page and "Newest" in page
    assert (await titles(show="failed"))[0] == ["message 0"]
    assert (await titles(show="waiting"))[0] == ["wants a yes"]
    assert (await titles(show="mine"))[0] == ["message 2", "message 1"]
    assert (await titles(agent="loop"))[0] == first
    assert (await titles(agent="nobody"))[0] == []
    for odd in ({"show": "x"}, {"before": "9" * 30}, {"before": "x"}):
        assert (await titles(**odd))[0] == first


async def test_the_steps_with_a_yes_in_between(queue, settings, browser):
    @tool
    async def send(to: str = "Carol") -> str:
        """Send it."""
        return "sent <b>today</b>"

    worker = make_worker(queue, settings, ["send"], [send], {"send": Access.ASK})
    run = await queue.enqueue("send it", requested_by=BOB)
    await as_admin(browser, queue)
    async with serving(worker):
        [action] = await waiting(queue, run)
        page = await show(browser, run)
        assert "Waiting for a yes" in names(page) and "so far" in page.text
        await queue.decide(run.id, action.id, True, "go on", BOB)
        await finish(queue, run)
    # The yes took an hour.
    await sql(
        queue,
        "update run_events set created_at = created_at - interval '1 hour' where id <= "
        "(select id from run_events where kind = 'waiting')",
    )
    page = await show(browser, run)
    assert names(page) == [
        "Model chose: Send",
        "Waited for a yes",
        "Send",
        "Model wrote the answer",
    ]
    # The wait is chosen by itself, as it needs a look. It does not count as work.
    assert "Yes, by bob@acme.test" in page.text and "go on" in page.text
    assert re.search(r"\d\.\d s of work, \$2\.00\. Waiting for a person: 1 h 0 min", page.text)
    page = await show(browser, run, step=2)
    assert "sent &lt;b&gt;today&lt;/b&gt;" in page.text and "<b>today" not in page.text
    for odd in ("99", "-1", "x", "9" * 40):
        assert (await show(browser, run, step=odd)).status_code == 200


async def test_an_agent_that_loop_asked_is_shown_inside(queue, one_at_a_time, browser):  # noqa: F811
    await make_agent(queue, "handbook", ["current_time"])
    its_model = ScriptedModel(steps=["current_time"], args={"timezone": "UTC"})
    run = await queue.enqueue("How many days?", requested_by=BOB)
    async with serving(with_agents(queue, one_at_a_time, asker(), its_model)):
        await finish(queue, run)
    await enter(browser, queue, BOB)
    page = await show(browser, run)
    shown = names(page)
    assert shown == [
        "Model chose: handbook",
        "handbook",
        "Model chose: Current time",
        "Current time",
        "Model wrote the answer",
        "Model wrote the answer",
    ]
    depths = re.findall(r"padding-left: (\d+)px", page.text)
    assert depths == ["0", "0", "18", "18", "18", "0"]
    assert "$4.00" in page.text  # Of both together.
    # It is not a conversation of its own, and is found by the agent's name.
    page = (await browser.get(LIST, params={"agent": "handbook"})).text
    assert page.count('<td class="name">') == 1 and "How many days?" in page
    asked = await (
        await sql(queue, "select thread_id from runs where asked_by = %s", run.id)
    ).fetchone()
    assert (await browser.get(f"{LIST}/{asked['thread_id']}")).status_code == 404


async def test_a_run_that_failed_says_why(queue, settings, browser):
    @tool
    async def flaky() -> str:
        """Fails."""
        raise ConnectionError("network <down>")

    settings = settings.model_copy(update={"max_attempts": 1})
    run = await queue.enqueue("try", requested_by=BOB)
    async with serving(make_worker(queue, settings, ["flaky"], [flaky], {"flaky": Access.ALLOW})):
        await finish(queue, run)
    await enter(browser, queue, BOB)
    page = await show(browser, run)
    assert names(page) == ["Model chose: Flaky", "Flaky", "Failed"]
    assert "network &lt;down&gt;" in page.text and "network <down>" not in page.text


async def test_an_email_and_its_draft(queue, browser):
    mailbox = FakeMailbox()
    watcher = EmailWatcher(queue, mailbox)
    await watcher.take_new()
    mailbox.inbox.append(replace(EMAIL, body="<script>alert(1)</script>"))
    await watcher.take_new()
    await finish_with(queue, "It costs ten euros a month.")
    [run] = await (await sql(queue, "select id, thread_id from runs where agent <> ''")).fetchall()
    await as_admin(browser, queue)
    page = (await browser.get(LIST)).text
    assert f"Email: {EMAIL.subject}" in page
    page = (await browser.get(f"{LIST}/{run['thread_id']}")).text
    assert "It costs ten euros a month." in page
    assert "&lt;script&gt;alert(1)" in page and "<script" not in page
    # Someone else's inbox is out of reach for whoever is no admin.
    await enter(browser, queue, BOB)
    assert (await browser.get(f"{LIST}/{run['thread_id']}")).status_code == 404


async def test_what_was_deleted_is_not_shown(queue, settings, browser):
    run = await queue.enqueue("a secret", requested_by=BOB)
    async with serving(make_worker(queue, settings, [], [], {})):
        await finish(queue, run)
    await sql(queue, "update runs set finished_at = now() - interval '99 days'")
    assert await delete_old(queue.pool, 30) == 1
    await enter(browser, queue, BOB)
    assert "Deleted, as it is old" in (await browser.get(LIST)).text
    page = (await show(browser, run)).text
    assert "a secret" not in page and "$1.00" in page


async def test_records_from_before_calls_had_names(queue, browser):
    """Runs from an earlier version, whose events do not say which call they belong to."""
    run = await queue.enqueue("old", requested_by=BOB)
    async with queue.pool.connection() as conn:
        for kind, detail in (
            ("started", {"attempt": 1}),
            ("model_call", {"input_tokens": 9, "output_tokens": 1, "seconds": None}),
            ("tool_started", {"tool": "jira__find_issue", "args": "{'words': 'cut o"}),
            ("tool_started", {"tool": "jira__find_issue", "args": "{'words': 'b'}"}),
            ("tool_finished", {"tool": "jira__find_issue", "result": "first"}),
            ("tool_finished", {"tool": "jira__find_issue", "result": "second"}),
            ("tool_finished", {"tool": "never_begun", "result": "x"}),
            ("agent_asked", {"agent": "gone", "asked": str(uuid4())}),
            ("something_new", {}),
        ):
            await log_event(conn, run.id, kind, **detail)
    await enter(browser, queue, BOB)
    page = await show(browser, run, step=1)
    tool_step = "Find issue, in jira"
    assert names(page) == [f"Model chose: {tool_step}", tool_step, tool_step]
    assert "{&#39;words&#39;: &#39;cut o" in page.text and "first" in page.text
    assert "Words: b" in (await show(browser, run, step=2)).text


async def test_a_list_holds_the_agents_a_person_may_know(queue, browser):
    await make_agent(queue, "haiku", owner=ALICE)
    await CustomAgents(queue.pool).for_inbox(ALICE)
    await enter(browser, queue, BOB)
    page = (await browser.get(LIST)).text
    assert "<option>haiku</option>" in page and "<option>email" not in page
    await as_admin(browser, queue)
    assert "<option>email" in (await browser.get(LIST)).text


def test_the_clock_stands_still_while_nothing_works():
    start = datetime(2026, 12, 28, tzinfo=UTC)

    def at(seconds):
        return start + timedelta(seconds=seconds)

    def events(*pairs):
        return [{"created_at": at(seconds), "kind": kind} for seconds, kind in pairs]

    waited = events((0, "started"), (4, "waiting"), (5, "approved"), (100, "started"))
    assert list(worked(waited, at(103))) == [(at(0), at(4)), (at(100), at(103))]
    # A worker that crashed counts up to the last that was heard of it.
    crashed = events((0, "started"), (2, "model_call"), (50, "started"), (51, "succeeded"))
    assert list(worked(crashed)) == [(at(0), at(2)), (at(50), at(51))]
    # Two that work at the same time count once.
    clock = Clock([(at(0), at(4)), (at(2), at(6)), (at(100), at(103))])
    assert (clock.total, clock.at(at(5)), clock.at(at(50)), clock.at(at(101))) == (9, 5, 6, 7)
    assert Clock([]).total == 0
