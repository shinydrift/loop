"""loop's web application: who gets in, what they see, and whether it is what happened."""

import base64
import json
import re
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, quote_plus, urlsplit
from uuid import uuid4

import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from httpx import ASGITransport, AsyncClient
from langchain_core.tools import tool
from pages import data, key, payload, words
from scripted import ScriptedModel
from test_asking import asker, make_agent, one_at_a_time  # noqa: F401
from test_asking import make_worker as with_agents
from test_custom import for_email, sql
from test_email import EMAIL, FakeMailbox, finish_with
from test_gmail import CLIENT
from test_guard import make_worker, waiting
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import leavers
from loop_server.check import problem_with
from loop_server.config import UiSettings
from loop_server.db import log_event
from loop_server.email import EmailWatcher
from loop_server.google import GoogleIdentity
from loop_server.guard import Access
from loop_server.memory import DREAMER, TEAM_DREAMER
from loop_server.retention import delete_old
from loop_server.roles import Roles
from loop_server.traces import Clock, worked
from loop_server.ui import create_ui
from loop_server.visits import Visits

ALICE, BOB = "alice@acme.test", "bob@acme.test"
LIST = "/conversations"
URL = "http://127.0.0.1:8001"
KNOWN = "insert into roles values (%s, 'builder', 'test') on conflict do nothing"


class FakeGoogle:
    """Signs in whoever `claims` says, once for each code."""

    def __init__(self):
        self.claims, self.forms = {}, []

    def signs_in(self, email, **claims):
        self.claims = {
            "iss": "https://accounts.google.com",
            "aud": "client",
            "exp": time.time() + 3600,
            "email": email,
            "email_verified": True,
            "hd": "acme.test",
        } | claims

    async def token(self, request):
        self.forms.append(dict(await request.post()))
        if self.forms[-1]["code"] != "good":
            return web.json_response({"error": "invalid_grant"}, status=400)
        body = base64.urlsafe_b64encode(json.dumps(self.claims).encode()).decode().rstrip("=")
        return web.json_response({"id_token": f"x.{body}.x", "access_token": "a"})


@pytest_asyncio.fixture
async def google(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    fake = FakeGoogle()
    app = web.Application()
    app.router.add_post("/token", fake.token)
    async with TestServer(app) as server:
        fake.url = str(server.make_url("/token"))
        yield fake


@asynccontextmanager
async def serving_ui(database_url, google, url=URL):
    settings = UiSettings(database_url=database_url, ui_url=url, **CLIENT)
    app = create_ui(settings, GoogleIdentity(settings, f"{url}/signed-in", google.url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url=url) as client,
    ):
        client.google = google
        yield client


@pytest_asyncio.fixture
async def browser(queue, database_url, google):
    async with serving_ui(database_url, google) as client:
        yield client


async def begin(browser, then=""):
    """What the browser sends Google when someone presses the button."""
    page = await browser.get("/sign-in", params={"then": then})
    assert page.status_code == 303
    address = urlsplit(page.headers["location"])
    assert address.hostname == "accounts.google.com"
    return dict(parse_qsl(address.query))


async def enter(browser, queue, person, then=""):
    """Sign in as someone whom loop knows."""
    await sql(queue, KNOWN, person)
    browser.cookies.clear()
    browser.google.signs_in(person)
    asked = await begin(browser, then)
    return await browser.get("/signed-in", params={"code": "good", "state": asked["state"]})


async def as_admin(browser, queue):
    await Roles(queue.pool).give(ALICE, "admin", "test")
    await enter(browser, queue, ALICE)


def names(page):
    """The steps of a conversation, in their order."""
    return [step["name"] for step in data(page)["steps"]]


def facts(page, step):
    """What the browser shows once that step is chosen."""
    return "\n".join(f"{one['what']}: {one['text']}" for one in data(page)["steps"][step]["facts"])


async def show(browser, shown, **query):
    return await browser.get(f"{LIST}/{shown.thread_id}", params=query)


async def test_signing_in_with_google(queue, browser):
    page = await browser.get(LIST)
    assert page.status_code == 401 and data(page)["link"] == "/sign-in?then=%2Fconversations"
    await sql(queue, KNOWN, BOB)
    browser.google.signs_in("Bob@acme.test")
    asked = await begin(browser)
    # Only who they are, and nothing that lasts.
    assert asked["scope"] == "openid email" and "access_type" not in asked
    assert asked["redirect_uri"] == f"{URL}/signed-in"
    answer = {"code": "good", "state": asked["state"]}
    entered = await browser.get("/signed-in", params=answer)
    assert (entered.status_code, entered.headers["location"]) == (303, LIST)
    kept = entered.headers["set-cookie"].lower()
    assert "httponly" in kept and "samesite=lax" in kept
    [form] = browser.google.forms
    assert len(form["code_verifier"]) > 42 and form["redirect_uri"] == asked["redirect_uri"]
    page = await browser.get(LIST)
    assert page.status_code == 200 and payload(page)["visitor"]["person"] == BOB
    assert "script-src 'self';" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    # The answer from Google works once.
    assert (await browser.get("/signed-in", params=answer)).status_code == 400

    secret = browser.cookies["loop_visit"]
    assert "signed out" in words(await browser.post("/sign-out"))
    browser.cookies.set("loop_visit", secret)
    assert (await browser.get(LIST)).status_code == 401


async def test_who_is_not_let_in(queue, browser):
    await sql(queue, KNOWN, BOB)

    async def attempt(code="good", state=None):
        browser.cookies.clear()
        asked = await begin(browser)
        params = {"code": code, "state": state or asked["state"]}
        page = await browser.get("/signed-in", params=params)
        assert (await browser.get(LIST)).status_code == 401
        return page.status_code, words(page)

    google = browser.google
    google.signs_in(BOB)
    # Someone else's link, which would sign this browser in as them.
    assert (await attempt(state="another"))[0] == 400
    assert (await attempt(code=""))[0] == 400
    assert (await attempt(code="bad"))[0] == 403
    # Google does not run the account, so it cannot tell who has the address now.
    google.signs_in(BOB, hd=None)
    assert "Google Workspace" in (await attempt())[1]
    google.signs_in(BOB, email_verified=False)
    assert (await attempt())[0] == 403
    for wrong in ({"aud": "another"}, {"iss": "https://evil.test"}, {"exp": 1}):
        google.signs_in(BOB, **wrong)
        assert (await attempt())[0] == 502
    google.signs_in("<b>stranger@acme.test")
    assert (await attempt())[0] == 403
    google.signs_in("stranger@gmail.com", hd=None)
    status, text = await attempt()
    assert status == 403 and "does not know stranger@gmail.com" in text
    # Having asked for something is enough.
    await queue.enqueue("hello", requested_by="stranger@gmail.com")
    browser.cookies.clear()
    asked = await begin(browser)
    page = await browser.get("/signed-in", params={"code": "good", "state": asked["state"]})
    assert page.status_code == 303


async def test_signing_in_leads_back_to_the_page_but_never_to_another_site(queue, browser):
    path = f"{LIST}/{uuid4()}?run=1&step=2"
    page = await browser.get(path)
    assert data(page)["link"] == f"/sign-in?then={quote_plus(path)}"
    assert (await enter(browser, queue, BOB, path)).headers["location"] == path
    for path in ("/skills", "/people", "/settings", "/connections/tracker", "/health", "/waiting"):
        assert (await enter(browser, queue, BOB, path)).headers["location"] == path
    for odd in (
        "https://evil.test",
        "//evil.test",
        "/conversations.evil.test",
        "/sign-out",
        "\u20ac",
    ):
        assert (await enter(browser, queue, BOB, odd)).headers["location"] == LIST
    # Google sends people back to one address only, so signing in begins there.
    page = await browser.get("http://localhost:8001/sign-in")
    assert page.headers["location"].startswith(f"{URL}/sign-in")
    assert (await browser.get("/")).headers["location"] == LIST
    assert (await browser.get("/healthz")).json() == {"status": "ok"}


async def test_visits_end_and_leavers_stay_out(queue, browser, slack):  # noqa: F811
    await enter(browser, queue, BOB)
    await sql(queue, "update visits set expires_at = now()")
    assert (await browser.get(LIST)).status_code == 401
    await enter(browser, queue, BOB)
    await queue.enqueue("mine", requested_by=BOB)
    assert BOB in await leavers.people(queue.pool)
    await leavers.end_all(queue.pool, BOB)
    assert (await browser.get(LIST)).status_code == 401
    # Their Google account still works, and does not help them.
    browser.google.signs_in(BOB)
    assert await Visits(queue.pool).begin(BOB) is None
    # Back in Slack, they are let in again.
    await slack.event("UBOB", "stop", "D1")
    assert await Visits(queue.pool).begin(BOB)


async def test_times_are_in_the_timezone_from_slack(queue, browser):
    run = await queue.enqueue(
        "From Bob (bob@acme.test, timezone Asia/Tokyo):\nhello", requested_by=BOB
    )
    await sql(queue, "update runs set created_at = '2025-03-01 20:00+00' where id = %s", run.id)
    await enter(browser, queue, BOB)
    page = await browser.get(LIST)
    assert payload(page)["visitor"]["timezone"] == "Asia/Tokyo"
    assert data(page)["turns"][0]["at"] == "02 Mar 2025"


async def test_the_cookies_only_go_over_https_on_a_real_server(queue, database_url, google):
    url = "https://loop.acme.test"
    async with serving_ui(database_url, google, url) as client:
        entered = await enter(client, queue, BOB)
        kept = entered.headers["set-cookie"]
        assert kept.startswith("__Host-loop_visit=") and "Secure" in kept and "Path=/;" in kept
        assert (await client.get(LIST)).status_code == 200


async def test_the_address_has_to_be_one_that_works(monkeypatch, database_url):
    monkeypatch.setenv("LOOP_DATABASE_URL", database_url)
    assert "LOOP_GMAIL_CLIENT_ID" in await problem_with("ui")
    monkeypatch.setenv("LOOP_GMAIL_CLIENT_ID", "client")
    monkeypatch.setenv("LOOP_GMAIL_CLIENT_SECRET", "secret")
    assert await problem_with("ui") is None
    for odd in ("http://loop.acme.test", "https://acme.test/loop"):
        monkeypatch.setenv("LOOP_UI_URL", odd)
        assert "LOOP_UI_URL" in await problem_with("ui")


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
    page = words(await browser.get(LIST))
    assert "Bob's question" in page and "Alice's" not in page and "program" not in page
    page = words(await show(browser, b))
    assert "answer 1: Bob's question" in page and "Alice in a thread" not in page
    for run in (a, api):
        assert (await show(browser, run)).status_code == 404
    # Nor by naming the run of someone else in a conversation of their own.
    assert "Alice in a thread" not in words(await show(browser, b, run=shared.id))
    assert (await browser.get(f"{LIST}/{uuid4()}")).status_code == 404
    assert (await browser.get(f"{LIST}/nonsense")).status_code == 404

    await as_admin(browser, queue)
    page = words(await browser.get(LIST))
    assert "Alice's question" in page and "From a program" in page
    # The conversation that both wrote in is there once, with its newest message.
    assert "Alice in a thread" in page and "Bob's question" not in page
    assert "Notes of Bob" not in page
    page = words(await show(browser, b))
    assert "Bob's question" in page and "Alice in a thread" in page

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
        return [turn["title"] for turn in data(page)["turns"]], data(page)

    first, page = await titles()
    assert first == ["wants a yes", "message 2"]
    older = re.fullmatch(r"/conversations\?before=(\d+)", page["more"])[1]
    second, page = await titles(before=older)
    assert second == ["message 1", "message 0"] and page["more"] is None and page["newest"] == LIST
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
        assert "Waiting for a yes" in names(page) and data(page)["steps"][-1]["is_open"]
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
    shown = data(page)
    assert shown["chosen"] == 1
    assert "Yes, by bob@acme.test" in facts(page, 1) and "go on" in facts(page, 1)
    assert re.fullmatch(r"\d\.\d s", shown["turn"]["time"]) and shown["turn"]["cost"] == "$2.00"
    assert shown["waited"] == "1 h 0 min"
    assert "sent <b>today</b>" in facts(page, 2) and "<b>today" not in page.text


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
    assert [step["depth"] for step in data(page)["steps"]] == [0, 0, 1, 1, 1, 0]
    assert data(page)["turn"]["cost"] == "$4.00"  # Of both together.
    # What was passed on, what came back and what that cost.
    passed_on = facts(page, 1)
    assert "Asked: How many days carry over?" in passed_on and "Answered: answer" in passed_on
    assert "Cost: $" in passed_on
    # It is not a conversation of its own, and is found by the agent's name.
    page = await browser.get(LIST, params={"agent": "handbook"})
    assert [turn["title"] for turn in data(page)["turns"]] == ["How many days?"]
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
    assert "network <down>" in words(page) and "network <down>" not in page.text


async def test_an_email_and_its_draft(queue, browser):
    mailbox = FakeMailbox()
    await for_email(queue, mailbox.address)
    watcher = EmailWatcher(queue, mailbox)
    await watcher.take_new()
    mailbox.inbox.append(replace(EMAIL, body="<script>alert(1)</script>"))
    await watcher.take_new()
    await finish_with(queue, "It costs ten euros a month.")
    [run] = await (await sql(queue, "select id, thread_id from runs where agent <> ''")).fetchall()
    await as_admin(browser, queue)
    page = words(await browser.get(LIST))
    assert f"Email: {EMAIL.subject}" in page
    page = await browser.get(f"{LIST}/{run['thread_id']}")
    assert "It costs ten euros a month." in words(page)
    assert "<script>alert(1)" in words(page) and "<script>alert" not in page.text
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
    assert "Deleted, as it is old" in words(await browser.get(LIST))
    page = await show(browser, run)
    assert "a secret" not in page.text and data(page)["turn"]["cost"] == "$1.00"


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
    page = await show(browser, run)
    tool_step = "Find issue, in jira"
    assert names(page) == [f"Model chose: {tool_step}", tool_step, tool_step]
    assert "{'words': 'cut o" in facts(page, 1) and "first" in facts(page, 1)
    assert "Words: b" in facts(page, 2)


async def test_a_list_holds_the_agents_a_person_may_know(queue, browser):
    await make_agent(queue, "haiku", owner=ALICE)
    await for_email(queue, ALICE)
    await enter(browser, queue, BOB)
    known = data(await browser.get(LIST))["agents"]
    assert "haiku" in known and "email" not in known
    await as_admin(browser, queue)
    assert "email" in data(await browser.get(LIST))["agents"]


async def test_what_loop_does_in_the_background(queue, browser):
    mine = await queue.enqueue("the day", requested_by=BOB, agent=DREAMER)
    await queue.enqueue("the day", requested_by=ALICE, agent=DREAMER)
    team = await queue.enqueue("findings", requested_by=BOB, agent=TEAM_DREAMER)
    talk = await queue.enqueue("hi", requested_by=BOB)
    handover = await queue.enqueue("sum up", talk.thread_id, requested_by=BOB)
    await sql(queue, "update runs set purpose = 'handover' where id = %s", handover.id)
    await enter(browser, queue, BOB)
    shown = data(await browser.get(LIST))["turns"]
    assert [row["thread"] for row in shown] == [str(talk.thread_id)]
    page = await browser.get(LIST, params={"show": "background"})
    assert len(data(page)["turns"]) == 2 and "Reread the day" in words(page)
    assert "Hand a long conversation over" in words(page)
    # It is not part of the conversation, unless somebody asks for it.
    assert "Hand a long" not in words(await show(browser, talk))
    assert "Hand a long" in words(await show(browser, talk, run=handover.id))
    assert (await show(browser, mine, run=mine.id)).status_code == 200
    # This one goes through what the whole team wrote.
    assert (await show(browser, team, run=team.id)).status_code == 404
    await as_admin(browser, queue)
    page = await browser.get(LIST, params={"show": "background"})
    assert len(data(page)["turns"]) == 4
    assert (await show(browser, team, run=team.id)).status_code == 200


async def test_stopping_what_runs(queue, browser):
    run = await queue.enqueue("long work", requested_by=ALICE)
    path = f"{LIST}/{run.thread_id}"
    await enter(browser, queue, BOB)
    form = {"key": key(await browser.get(LIST)), "run": str(run.id)}
    assert (await browser.post(path, data=form)).status_code == 404
    assert not (await queue.get(run.id)).stop_requested
    await enter(browser, queue, ALICE)
    assert (await browser.post(path, data=form)).status_code == 403
    page = await show(browser, run)
    assert data(page)["is_running"]
    form["key"] = key(page)
    assert (await browser.post(path, data=form)).status_code == 303
    now = await queue.get(run.id)
    assert now.stop_requested or now.status == "stopped"
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    page = await browser.post(path, data=form)
    assert page.status_code == 400 and "Nothing is running" in words(page)
    assert not data(await show(browser, run))["is_running"]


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


async def test_the_format_of_what_was_said(queue, settings, browser):
    in_slack = await queue.enqueue(
        "Is <https://a.example|this> *done*?", None, "slack:1:C1:1", ALICE
    )
    others = await queue.enqueue("From *a program*", requested_by=ALICE)
    async with serving(make_worker(queue, settings, [], [], {})):
        await finish(queue, in_slack, others)
    await sql(queue, "update runs set outside_text = true where id = %s", others.id)
    await as_admin(browser, queue)
    [turn] = data(await show(browser, in_slack))["turns"]
    assert turn["asked"] == "Is [this](https://a.example) **done**?" and turn["has_links"]
    assert not turn["asked_is_text"] and not turn["answer_is_text"]
    # Its answer could have been made to lead somewhere.
    [turn] = data(await show(browser, others))["turns"]
    assert turn["asked"] == "From *a program*" and not turn["has_links"]
    await sql(queue, "update runs set status = 'failed', error = '*x*' where id = %s", others.id)
    [turn] = data(await show(browser, others))["turns"]
    assert turn["answer_is_text"]
