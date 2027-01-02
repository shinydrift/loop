"""Connecting Gmail from Slack, with local stand-ins for Slack and Google."""

import re
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from test_custom import sql
from test_gmail import CLIENT, fake  # noqa: F401
from test_slack import slack  # noqa: F401

from loop_server.api import create_app
from loop_server.config import ApiSettings, Settings
from loop_server.connect import mail_router
from loop_server.gmail import Gmail
from loop_server.google import GoogleSignIn
from loop_server.signin import GMAIL, SignIns
from loop_server.slack import make_app, make_client

ALICE, BOB = "alice@acme.test", "bob@acme.test"
BASE = "http://127.0.0.1:8000"


@pytest.fixture
def sign_ins(queue, settings, fake):  # noqa: F811
    config = Settings(**{**settings.model_dump(), **CLIENT})
    google = GoogleSignIn(config, f"{BASE}/connect/gmail", f"{fake.url}/token")
    return SignIns(queue.pool, Fernet.generate_key().decode(), None, google)


@pytest.fixture
def chat(queue, slack, sign_ins):  # noqa: F811
    client = make_client("xoxb-1", f"{slack.url}/")
    slack.app = make_app(queue, client, "T1", sign_ins, is_local=True)
    return slack


@pytest_asyncio.fixture
async def browser(settings, sign_ins, fake):  # noqa: F811
    config = Settings(**{**settings.model_dump(), **CLIENT})

    def gmail(session, settings, token):
        return Gmail(session, settings, token, fake.url, f"{fake.url}/token")

    app = create_app(ApiSettings(database_url=settings.database_url, api_key="k" * 16))
    app.include_router(mail_router(config, sign_ins, GMAIL, gmail))
    async with AsyncClient(transport=ASGITransport(app), base_url=BASE) as client:
        yield client


def query_of(text):
    link = re.search(r"<(https://accounts\.google\.com/[^|]+)\|", text)[1].replace("&amp;", "&")
    return {name: value[0] for name, value in parse_qs(urlsplit(link).query).items()}


async def test_connecting_from_a_channel(queue, chat, browser, sign_ins, fake):  # noqa: F811
    fake.address = "Alice@acme.test"
    await chat.event("UALICE", "<@UBOT> connect gmail", "C1", ts="5.0")
    [text] = await chat.said("UALICE")
    assert "accounts.google.com" not in str(chat.texts("C1")) and "computer that I run on" in text
    query = query_of(text)
    assert query["redirect_uri"] == f"{BASE}/connect/gmail"
    answer = {"code": "c", "state": query["state"]}
    page = await browser.get("/connect/gmail", params=answer)
    assert page.status_code == 200 and "is connected" in page.text
    assert page.headers["cache-control"] == "no-store"
    assert await sign_ins.inboxes() == {ALICE: "refresh"}
    stored = await (await sql(queue, "select secret from sign_ins")).fetchone()
    assert b"refresh" not in bytes(stored["secret"])
    form = next(call[1] for call in fake.calls if call[0] == "token")
    assert form["code_verifier"] and form["redirect_uri"] == query["redirect_uri"]
    # A link works once.
    assert (await browser.get("/connect/gmail", params=answer)).status_code == 400

    await chat.event("UALICE", "disconnect gmail", "D1")
    assert "disconnected" in (await chat.said("D1"))[0]
    assert await sign_ins.inboxes() == {}


async def test_someone_elses_inbox_is_refused(browser, sign_ins, fake):  # noqa: F811
    fake.address = BOB
    state = query_of(f"<{await sign_ins.start_link(ALICE)}|x>")["state"]
    page = await browser.get("/connect/gmail", params={"code": "c", "state": state})
    assert page.status_code == 403 and "Nothing was connected" in page.text
    assert await sign_ins.people() == []


async def test_links_that_do_not_work(queue, browser, sign_ins, fake):  # noqa: F811
    fake.address = ALICE

    async def new():
        return query_of(f"<{await sign_ins.start_link(ALICE)}|x>")["state"]

    async def opened(**query):
        return (await browser.get("/connect/gmail", params=query)).status_code

    replaced = await new()
    declined = await new()
    assert await opened(code="c", state=replaced) == 400
    assert await opened() == 400
    assert await opened(error="access_denied", state=declined) == 400
    assert await opened(code="c", state=declined) == 400
    late = await new()
    await sql(queue, "update sign_in_links set expires_at = now()")
    assert await opened(code="c", state=late) == 400
    dropped = await new()
    await sign_ins.drop_link(ALICE, GMAIL)
    assert await opened(code="c", state=dropped) == 400
    fake.refresh_works = False  # Google refuses the code.
    assert await opened(code="c", state=await new()) == 400
    assert await sign_ins.people() == []


async def test_a_server_without_google(queue, slack, database_url):  # noqa: F811
    slack.app = make_app(queue, make_client("xoxb-1", f"{slack.url}/"), "T1")
    await slack.event("UALICE", "connect gmail", "D1")
    assert "not set up" in (await slack.said("D1"))[0]
    app = create_app(ApiSettings(database_url=database_url, api_key="k" * 16))
    async with AsyncClient(transport=ASGITransport(app), base_url=BASE) as client:
        assert (await client.get("/connect/gmail")).status_code == 404


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("http://127.0.0.1:8000", True),
        ("http://localhost:8000/", True),
        ("https://loop.acme.test", False),
        ("http://loop.acme.test", None),
        ("loop.acme.test", None),
    ],
)
def test_the_public_address(database_url, url, local):
    if local is None:
        with pytest.raises(ValidationError, match="https://"):
            Settings(database_url=database_url, public_url=url)
    else:
        found = Settings(database_url=database_url, public_url=url)
        assert found.is_local is local and not found.public_url.endswith("/")
