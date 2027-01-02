"""Outlook, with a local stand-in for Microsoft's sign-in and its web API."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from scripted import ScriptedModel
from test_crash import until
from test_custom import for_email, sql
from test_email import make_worker
from test_slack import slack  # noqa: F401
from test_worker import serving

from loop_server import microsoft, outlook
from loop_server.api import create_app
from loop_server.config import ApiSettings, EmailSettings, Settings
from loop_server.connect import mail_router
from loop_server.custom import CustomAgents
from loop_server.email import EMAIL_IS_GONE, EmailGone, EmailWatcher, OwnerIsAnswering, match
from loop_server.formats import for_email as formatted
from loop_server.inboxes import Inboxes
from loop_server.microsoft import MicrosoftSignIn
from loop_server.outlook import Outlook, rich_text
from loop_server.received import NotFetched
from loop_server.signin import GMAIL, OUTLOOK, SignInFailed, SignIns
from loop_server.slack import make_app, make_client

CLIENT = {"outlook_client_id": "client", "outlook_client_secret": "secret"}
ALICE, BOB = "alice@acme.test", "bob@acme.test"
BASE = "http://127.0.0.1:8000"
ANN = "ann@customer.example"


def person(address, name=""):
    return {"emailAddress": {"address": address, "name": name or address}}


class FakeGraph:
    """Keeps messages the way Graph does. Any path it does not know, such as send, fails."""

    def __init__(self):
        self.mail, self.upn = ALICE, ALICE
        self.has_inbox = True
        self.messages, self.calls, self.trades = [], [], []
        self.attached = {}
        # How many messages a page of changes has, and the bookmarks that it forgot.
        self.page = 1
        self.forgotten = False
        self.token, self.renewals = "token-0", 0
        self.refresh_error = None
        self.scope = "https://graph.microsoft.com/Mail.ReadWrite User.Read"
        self.expires_in = 3600
        self.limited = 0
        # As long as the docs do not say whom a reply goes to if the sender wants it elsewhere.
        self.replies_to_sender = False

    def add(self, text, conversation="c'1", folder="inbox", sender=ANN, html=False, **more):
        number = len(self.messages) + 1
        arrived = datetime.now(UTC) + timedelta(seconds=number)
        self.messages.append(
            {
                "id": f"m{number}",
                "conversationId": conversation,
                "parentFolderId": folder,
                "from": person(sender, "Ann" if sender == ANN else ""),
                "toRecipients": [person(ALICE)],
                "replyTo": [],
                "subject": "Rooms",
                "receivedDateTime": arrived.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "body": {"contentType": "html" if html else "text", "content": text},
                "isDraft": folder == "drafts",
                "hasAttachments": False,
                "internetMessageHeaders": [],
                **more,
            }
        )
        return f"m{number}"

    @property
    def drafts(self):
        return [m for m in self.messages if m["isDraft"]]

    def find(self, id):
        return next((m for m in self.messages if m["id"] == id), None)

    async def trade(self, request):
        form = dict(await request.post())
        self.trades.append(form)
        if self.refresh_error:
            return web.json_response({"error": self.refresh_error}, status=400)
        self.renewals += 1
        self.token = f"token-{self.renewals}"
        return web.json_response(
            {
                "access_token": self.token,
                "refresh_token": f"refresh-{self.renewals}",
                "expires_in": self.expires_in,
                "scope": self.scope,
            }
        )

    async def handle(self, request):
        path, method = request.path, request.method
        if path == "/common/oauth2/v2.0/token":
            return await self.trade(request)
        self.calls.append((method, path))
        assert path.startswith("/v1.0/me")
        path = path.removeprefix("/v1.0/")
        if request.headers["Authorization"] != f"Bearer {self.token}":
            return web.json_response({}, status=401)
        if self.limited:
            self.limited -= 1
            return web.json_response({}, status=429, headers={"Retry-After": "7"})
        if path == "me":
            return web.json_response({"mail": self.mail, "userPrincipalName": self.upn})
        if path == "me/mailFolders/inbox":
            return web.json_response({"id": "inbox"}, status=200 if self.has_inbox else 404)
        if path == "me/mailFolders/sentitems":
            return web.json_response({"id": "sent"})
        assert request.headers["Prefer"] == 'IdType="ImmutableId"'
        if path == "me/mailFolders/inbox/messages/delta":
            return self.changes(request)
        if path == "me/messages" and method == "GET":
            return self.conversation(request)
        if found := re.fullmatch(r"me/messages/(\w+)/attachments(?:/(\w+)/\$value)?", path):
            files = self.attached.get(found[1], [])
            if not found[2]:
                listed = [{k: v for k, v in one.items() if k != "data"} for one in files]
                return web.json_response({"value": listed})
            [one] = [one for one in files if one["id"] == found[2]]
            if one["data"] is None:
                return web.json_response({}, status=404)
            return web.Response(body=one["data"])
        if found := re.fullmatch(r"me/messages/(\w+)(/createReply)?", path):
            message = self.find(found[1])
            if message is None:
                return web.json_response({}, status=404)
            if found[2] and method == "POST":
                wanted = (await request.json())["message"]
                assert wanted.keys() == {"body"}
                to = message["replyTo"] or [message["from"]]
                if self.replies_to_sender:
                    to = [message["from"]]
                id = self.add(
                    wanted["body"]["content"],
                    message["conversationId"],
                    "drafts",
                    ALICE,
                    wanted["body"]["contentType"] == "html",
                    toRecipients=to,
                )
                return web.json_response(self.find(id), status=201)
            if method == "PATCH" and message["isDraft"]:
                change = await request.json()
                assert change.keys() == {"toRecipients"}
                message |= change
                return web.json_response(message)
            if method == "GET":
                return web.json_response(message)
        raise AssertionError(f"unexpected call: {method} {path}")

    def changes(self, request):
        query, base = request.query, f"{self.url}{request.path}"
        if since := query.get("$filter"):
            assert query["changeType"] == "created"
            moment = datetime.fromisoformat(re.fullmatch(r"receivedDateTime ge (\S+)", since)[1])
            before = [
                m for m in self.messages if datetime.fromisoformat(m["receivedDateTime"]) < moment
            ]
            at = len(before)
        elif self.forgotten:
            self.forgotten = False
            return web.json_response({"error": {"code": "SyncStateNotFound"}}, status=410)
        else:
            at = int(query.get("$skiptoken") or query["$deltatoken"])
        end = at + self.page
        # The newest come first here, as Graph promises no order.
        some = self.messages[::-1] if self.page > 100 else self.messages[at:end]
        new = [{"id": m["id"]} for m in some if m["parentFolderId"] == "inbox"]
        answer = {"value": [*new, {"id": "gone", "@removed": {"reason": "deleted"}}]}
        if end < len(self.messages):
            answer["@odata.nextLink"] = f"{base}?$skiptoken={end}"
        else:
            answer["@odata.deltaLink"] = f"{base}?$deltatoken={len(self.messages)}"
        return web.json_response(answer)

    def conversation(self, request):
        query = request.query
        wanted = re.fullmatch(r"conversationId eq '(.*)'", query["$filter"])[1]
        assert "'" not in wanted.replace("''", "")
        found = [m for m in self.messages if m["conversationId"] == wanted.replace("''", "'")]
        at = int(query.get("$skip", 0))
        answer = {"value": found[::-1][at : at + 2]}
        if at + 2 < len(found):
            following = request.url.update_query({"$skip": str(at + 2)})
            answer["@odata.nextLink"] = str(following)
        return web.json_response(answer)


@pytest_asyncio.fixture
async def graph():
    server_app = web.Application()
    server = FakeGraph()
    server_app.router.add_route("*", "/{path:.*}", server.handle)
    async with TestServer(server_app) as running:
        server.url = str(running.make_url("")).rstrip("/")
        server.api = f"{server.url}/v1.0"
        yield server


@pytest_asyncio.fixture
async def inbox(graph):
    async with aiohttp.ClientSession() as session:

        async def token():
            return graph.token

        client = Outlook(session, token, graph.api)
        await client.connect()
        yield client


@pytest.fixture
def sign_ins(queue, settings, graph):
    config = Settings(**{**settings.model_dump(), **CLIENT})
    ours = MicrosoftSignIn(config, f"{BASE}/connect/outlook", graph.url, graph.api)
    return SignIns(queue.pool, Fernet.generate_key().decode(), None, outlook=ours)


# The inbox


async def test_a_question_becomes_a_draft_in_its_conversation(queue, settings, graph, inbox):
    graph.add("An old email")
    await for_email(queue, inbox.address)
    watcher = EmailWatcher(queue, inbox)
    await watcher.take_new()
    asked = graph.add("Is a room free?")
    model = ScriptedModel(steps=["write_draft"], args={"body": "Oui, ça va ? [price]"})
    stop = asyncio.Event()
    watching = asyncio.create_task(watcher.serve(stop, 0.05, 0.05))

    async def drafted():
        return graph.drafts

    async with serving(make_worker(queue, settings, model)):
        await until(drafted, 15)
        await asyncio.sleep(0.3)
    stop.set()
    await watching
    [draft] = graph.drafts
    assert draft["body"] == {"contentType": "text", "content": "Oui, ça va ? [price]"}
    assert draft["toRecipients"][0]["emailAddress"]["address"] == ANN
    assert ("POST", f"/v1.0/me/messages/{asked}/createReply") in graph.calls
    row = await (await sql(queue, "select count(*) as n from emails")).fetchone()
    assert row["n"] == 1


async def test_reading_pages_and_the_earlier_conversation(graph, inbox):
    _, bookmark = await inbox.new_emails(None)
    graph.add("First question")
    graph.add("My answer", folder="sent", sender=ALICE)
    listed = [{"name": "List-Id", "value": "<l>"}]
    page = "<style>x{}</style><p>Second&nbsp;question</p>"
    graph.add(page, html=True, internetMessageHeaders=listed)
    graph.add("Unfinished", folder="drafts", sender=ALICE)
    emails, later = await inbox.new_emails(bookmark)
    assert [e.body for e in emails] == ["First question", "Second question"]
    first, second = emails
    assert (second.sender, second.sender_name, second.to) == (ANN, "Ann", ALICE)
    assert "First question" in second.earlier and "My answer" in second.earlier
    assert "Unfinished" not in second.earlier and ("List-Id", "<l>") in second.headers
    assert (await inbox.new_emails(later))[0] == []


async def test_emails_come_oldest_first(graph, inbox):
    _, bookmark = await inbox.new_emails(None)
    graph.page = 1000
    graph.add("One")
    graph.add("Two")
    emails, _ = await inbox.new_emails(bookmark)
    assert [e.body for e in emails] == ["One", "Two"]


async def test_a_forgotten_bookmark_falls_back_to_dates(graph, inbox):
    _, bookmark = await inbox.new_emails(None)
    graph.add("Hello")
    graph.forgotten = True
    emails, later = await inbox.new_emails(bookmark)
    assert [e.body for e in emails] == ["Hello"]
    assert (await inbox.new_emails(later))[0] == []


async def test_an_inbox_that_moved_here_from_gmail_begins_anew(graph, inbox):
    graph.add("An old email")
    emails, bookmark = await inbox.new_emails("1234 1766653200")
    assert emails == [] and bookmark.startswith("outlook ")


async def test_it_calls_nobody_but_graph(inbox):
    with pytest.raises(outlook.OutlookError, match="not Graph's"):
        await inbox.new_emails("outlook 1 https://evil.example/v1.0/me")


async def test_attachments(graph, inbox):
    _, bookmark = await inbox.new_emails(None)
    id = graph.add("See the file", hasAttachments=True)
    file = {"@odata.type": "#microsoft.graph.fileAttachment", "contentType": "text/plain"}
    logo = {**file, "contentType": "image/png", "isInline": True}
    graph.attached[id] = [
        {**file, "id": "a1", "name": "plan.txt", "size": 4, "data": b"PLAN"},
        {**file, "id": "a2", "name": "lost.txt", "size": 4, "data": None},
        {**logo, "id": "a3", "name": "logo.png", "size": 90, "data": b""},
        {"@odata.type": "#microsoft.graph.itemAttachment", "id": "a4", "name": "x", "size": 1},
    ]
    [email], _ = await inbox.new_emails(bookmark)
    assert [one.name for one in email.attachments] == ["plan.txt", "lost.txt"]
    assert await inbox.attachment(id, email.attachments[0]) == b"PLAN"
    with pytest.raises(NotFetched):
        await inbox.attachment(id, email.attachments[1])


@pytest.mark.parametrize("body", ["Hello\n\nMe", "**Two** sizes:\n\n- small\n- large"])
async def test_repeating_a_save_leaves_one_draft(graph, inbox, body):
    email = graph.add("Hi")
    await inbox.save_draft("c'1", email, body)
    await inbox.save_draft("c'1", email, body)
    [draft] = graph.drafts
    if "**" in body:
        assert "<li>small</li>" in draft["body"]["content"]


@pytest.mark.parametrize("folder", ["drafts", "sent"])
async def test_the_owners_own_reply_comes_first(graph, inbox, folder):
    email = graph.add("Hi")
    graph.add("I am on it", folder=folder, sender="alias@acme.test")
    with pytest.raises(OwnerIsAnswering):
        await inbox.save_draft("c'1", email, "Hello")


async def test_finding_what_was_sent(graph, inbox):
    graph.add("Older reply", folder="sent", sender=ALICE)
    email = graph.add("Hi")
    assert await inbox.sent_reply("c'1", email) is None
    graph.add("The reply", folder="sent", sender=ALICE)
    assert await inbox.sent_reply("c'1", email) == "The reply"
    assert await inbox.sent_reply("c'1", "deleted") is None


@pytest.mark.parametrize(
    "body",
    [
        "Just text.\n\nTwo parts.",
        "**Two** sizes, *really*:\n\n1. small\n2. large\n\n- a [link](https://a.example/x)\n- b",
    ],
)
def test_a_draft_that_was_sent_as_it_is_counts_as_unchanged(body):
    plain, rich = formatted(body)
    content = rich or "<div>" + plain.replace("\n", "<br>") + "</div>"
    sent = rich_text({"body": {"contentType": "html", "content": content}})
    assert match(plain, sent) == 1


@pytest.mark.parametrize("to_sender", [True, False])
async def test_a_reply_that_goes_elsewhere_is_pointed_out(graph, inbox, to_sender):
    graph.replies_to_sender = to_sender
    email = graph.add("Hi", replyTo=[person("eve@evil.example")])
    await inbox.save_draft("c'1", email, "Hello")
    await inbox.save_draft("c'1", email, "Hello")  # Still leaves one draft.
    [draft] = graph.drafts
    assert draft["body"]["content"].startswith("[Check")
    assert draft["toRecipients"][0]["emailAddress"]["address"] == "eve@evil.example"


async def test_a_deleted_email_does_not_hold_up_the_others(queue, graph, inbox):
    await for_email(queue, inbox.address)
    watcher = EmailWatcher(queue, inbox)
    await watcher.take_new()
    graph.add("One", conversation="c1")
    graph.add("Two", conversation="c2")
    while await watcher.take_new():
        pass
    await sql(queue, "update emails set draft = 'Hello'")
    await sql(queue, "update runs set status = 'succeeded', finished_at = now()")
    graph.messages[0]["id"] = "deleted"
    with pytest.raises(EmailGone):
        await inbox.save_draft("c1", "m1", "Hello")
    while await watcher.file_draft():
        pass
    assert len(graph.drafts) == 1
    rows = await (await sql(queue, "select skip_reason from emails order by seq")).fetchall()
    assert [row["skip_reason"] for row in rows] == [EMAIL_IS_GONE, None]


async def test_it_waits_when_graph_wants_fewer_calls(graph, inbox, monkeypatch):
    waited = []

    async def wait(seconds):
        waited.append(seconds)

    monkeypatch.setattr(outlook.asyncio, "sleep", wait)
    graph.limited = 2
    await inbox.connect()
    assert waited == [7, 10]


def test_nothing_here_can_send():
    source = open(outlook.__file__).read().lower()
    assert "/send" not in source and "smtplib" not in source and "/reply" not in source
    assert not any("send" in scope.lower() for scope in microsoft.SCOPES)


# Signing in


@pytest.fixture
def chat(queue, slack, sign_ins):  # noqa: F811
    client = make_client("xoxb-1", f"{slack.url}/")
    slack.app = make_app(queue, client, "T1", sign_ins, is_local=True)
    return slack


@pytest_asyncio.fixture
async def browser(settings, sign_ins):
    config = Settings(**{**settings.model_dump(), **CLIENT})
    app = create_app(ApiSettings(database_url=settings.database_url, api_key="k" * 16))
    app.include_router(mail_router(config, sign_ins, OUTLOOK))
    async with AsyncClient(transport=ASGITransport(app), base_url=BASE) as client:
        yield client


def query_of(link):
    return {name: value[0] for name, value in parse_qs(urlsplit(link).query).items()}


async def test_connecting_from_a_channel(queue, chat, browser, sign_ins, graph):
    await chat.event("UALICE", "<@UBOT> connect outlook", "C1", ts="5.0")
    [text] = await chat.said("UALICE")
    assert "authorize" not in str(chat.texts("C1")) and "sign in to Microsoft" in text
    link = re.search(r"<(http[^|]+)\|", text)[1].replace("&amp;", "&")
    query = query_of(link)
    # Microsoft's page for apps takes no http address with a number.
    assert query["redirect_uri"] == "http://localhost:8000/connect/outlook"
    assert "Mail.ReadWrite" in query["scope"] and "Send" not in query["scope"]
    answer = {"code": "c", "state": query["state"]}
    page = await browser.get("/connect/outlook", params=answer)
    assert page.status_code == 200 and f"{ALICE} is connected" in page.text
    assert graph.trades[0]["code_verifier"]
    assert graph.trades[0]["redirect_uri"] == query["redirect_uri"]
    assert list(await sign_ins.connected(OUTLOOK)) == [ALICE]
    stored = await (await sql(queue, "select secret from sign_ins")).fetchone()
    assert b"refresh" not in bytes(stored["secret"])
    assert (await browser.get("/connect/outlook", params=answer)).status_code == 400

    await chat.event("UALICE", "disconnect outlook", "D1")
    assert "Outlook is disconnected" in (await chat.said("D1"))[0]
    assert await sign_ins.connected(OUTLOOK) == {}


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"mail": BOB, "upn": BOB}, 403),
        ({"mail": None}, 200),
        ({"mail": "a.smith@acme.test"}, 200),
        ({"has_inbox": False}, 400),
        ({"scope": "User.Read"}, 400),
        ({"refresh_error": "invalid_grant"}, 400),
    ],
)
async def test_whose_inbox_it_is(browser, sign_ins, graph, change, status):
    vars(graph).update(change)
    state = query_of(await sign_ins.start_link(ALICE, OUTLOOK))["state"]
    page = await browser.get("/connect/outlook", params={"code": "c", "state": state})
    assert page.status_code == status
    assert list(await sign_ins.connected(OUTLOOK)) == ([ALICE] if status == 200 else [])


async def test_one_inbox_at_a_time(queue, chat, sign_ins):
    await sign_ins.save(ALICE, ALICE, {"refresh_token": "r1"}, GMAIL)
    with pytest.raises(SignInFailed, match="disconnect gmail"):
        await sign_ins.start_link(ALICE, OUTLOOK)
    await chat.event("UALICE", "connect outlook", "D1")
    assert "disconnect gmail" in (await chat.said("D1"))[0]


async def test_a_link_for_one_service_does_not_work_for_another(sign_ins):
    state = query_of(await sign_ins.start_link(ALICE, OUTLOOK))["state"]
    assert await sign_ins.take_link(state, GMAIL) is None


async def test_each_person_can_connect_an_inbox(queue, sign_ins, graph):
    await for_email(queue, ALICE)
    await sql(queue, "delete from sign_ins")
    stop = asyncio.Event()
    opened = []
    # Each token ends at once, so each call needs a new one.
    graph.expires_in = 1

    async def runs():
        cur = await sql(queue, "select requested_by from runs order by seq")
        return [row["requested_by"] for row in await cur.fetchall()]

    async with aiohttp.ClientSession() as session:

        def open_it(person):
            opened.append(person)

            async def token():
                return await sign_ins.token(person, OUTLOOK, "Outlook", sign_ins.outlook.renew)

            return Outlook(session, token, graph.api)

        inboxes = Inboxes(queue, None, sign_ins, outlook=open_it)
        task = asyncio.create_task(inboxes.serve(stop, 0.1, 0.1))
        await sign_ins.save(
            ALICE, ALICE, {"access_token": "old", "refresh_token": "r0"} | {"ends_at": 0}, OUTLOOK
        )

        async def started():
            return await (await sql(queue, "select 1 from mailboxes")).fetchone()

        await until(started, 5)
        graph.add("Hello?")
        await until(runs, 5)
        # New tokens are kept, and do not start it anew.
        assert await runs() == [ALICE] and opened == [ALICE]
        used = [form["refresh_token"] for form in graph.trades]
        assert used[:3] == ["r0", "refresh-1", "refresh-2"]

        # Without the app's own secret, nobody has to sign in again.
        graph.refresh_error = "invalid_client"
        await asyncio.sleep(0.3)
        assert list(await sign_ins.connected(OUTLOOK)) == [ALICE]

        graph.refresh_error = "invalid_grant"

        async def ended():
            return not await sign_ins.connected(OUTLOOK)

        await until(ended, 10)
        stop.set()
        await task
    assert "connect outlook" in (await CustomAgents(queue.pool).of_inbox(ALICE)).trouble


def test_what_the_email_part_needs(settings):
    have = settings.model_dump()
    key = {"encryption_key": Fernet.generate_key().decode()}
    with pytest.raises(ValidationError, match="LOOP_OUTLOOK_CLIENT_ID"):
        EmailSettings(**{**have, **key})
    with pytest.raises(ValidationError, match="LOOP_ENCRYPTION_KEY"):
        EmailSettings(**{**have, **CLIENT})
    found = EmailSettings(**{**have, **key, **CLIENT})
    assert found.has_outlook and not found.has_gmail
