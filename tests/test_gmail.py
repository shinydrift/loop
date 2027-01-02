"""Gmail, with a local stand-in for its web API."""

import asyncio
import base64
import re
from email import message_from_bytes, policy
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer, unused_port
from cryptography.fernet import Fernet
from scripted import ScriptedModel
from test_crash import until
from test_custom import for_email
from test_email import make_worker
from test_worker import serving

from loop_server import cli
from loop_server import gmail as gmail_module
from loop_server.config import EmailSettings, GmailClientSettings
from loop_server.email import ACCESS, INSTRUCTIONS, EmailWatcher, OwnerIsAnswering, email_tools
from loop_server.gmail import Gmail, SignInExpired, body_text, html_text, login
from loop_server.google import SCOPES
from loop_server.inboxes import Inboxes
from loop_server.signin import GMAIL, SignIns

CLIENT = {"gmail_client_id": "client", "gmail_client_secret": "secret"}


def encode(text):
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


class FakeGmail:
    address = "me@example.com"

    """Keeps messages the way Gmail does. Any path it does not know, such as send, fails."""

    def __init__(self):
        self.messages, self.calls = [], []
        self.forgotten = 0
        # What is in large attachments, by id.
        self.attached = {}
        self.token = "token-1"
        self.refresh_works = True
        # Refuse calls after this many, until someone waits.
        self.calls_left = None

    def add(self, text, thread="t1", labels=("INBOX",), html=False, **headers):
        number = len(self.messages) + 1
        kind = "text/html" if html else "text/plain"
        named = {"From": "Ann <ann@customer.example>", "Subject": "Prices", "To": "me@example.com"}
        named |= {"Message-ID": f"<{number}@x>"}
        named |= {key.replace("_", "-"): value for key, value in headers.items()}
        self.messages.append(
            {
                "id": f"m{number}",
                "threadId": thread,
                "labelIds": list(labels),
                "internalDate": str(1_766_653_200_000 + number * 1000),
                "payload": {
                    "mimeType": "multipart/mixed",
                    "headers": [{"name": k, "value": v} for k, v in named.items()],
                    "parts": [
                        {"mimeType": kind, "body": {"data": encode(text)}},
                        {"mimeType": kind, "filename": "a.txt", "body": {"data": encode("FILE")}},
                    ],
                },
            }
        )
        return f"m{number}"

    @property
    def drafts(self):
        return [m for m in self.messages if "DRAFT" in m["labelIds"]]

    async def handle(self, request):
        path = request.path
        if path == "/token":
            form = await request.post()
            self.calls.append(("token", dict(form)))
            if not self.refresh_works:
                return web.json_response({"error": "invalid_grant"}, status=400)
            answer = {"access_token": self.token, "expires_in": 3600, "scope": " ".join(SCOPES)}
            return web.json_response({**answer, "refresh_token": "refresh"})
        self.calls.append((request.method, path))
        if request.headers["Authorization"] != f"Bearer {self.token}":
            return web.json_response({}, status=401)
        if self.calls_left == 0:
            error = {"code": 403, "errors": [{"reason": "rateLimitExceeded"}]}
            return web.json_response({"error": error}, status=403)
        if self.calls_left is not None:
            self.calls_left -= 1
        if path == "/profile":
            return web.json_response(
                {"emailAddress": self.address, "historyId": str(len(self.messages))}
            )
        if path == "/history":
            start = int(request.query["startHistoryId"])
            if start < self.forgotten:
                return web.json_response({}, status=404)
            # One per page, to exercise paging.
            at = int(request.query.get("pageToken", start))
            new = [m for m in self.messages[at : at + 1] if "INBOX" in m["labelIds"]]
            answer = {"historyId": str(len(self.messages))}
            answer["history"] = [
                {"id": str(at + 1), "messagesAdded": [{"message": {"id": m["id"]}}]} for m in new
            ]
            if at + 1 < len(self.messages):
                answer["nextPageToken"] = str(at + 1)
            return web.json_response(answer)
        if path == "/messages":
            assert re.fullmatch(r"in:inbox after:\d+", request.query["q"])
            found = [{"id": m["id"]} for m in self.messages if "INBOX" in m["labelIds"]]
            return web.json_response({"messages": found})
        if "/attachments/" in path:
            data = self.attached[path.split("/")[4]]
            if data is None:
                return web.json_response({}, status=404)
            encoded = base64.urlsafe_b64encode(data).decode().rstrip("=")
            return web.json_response({"data": encoded, "size": len(data)})
        if path.startswith("/messages/") and request.method == "GET":
            found = [m for m in self.messages if m["id"] == path.split("/")[2]]
            return web.json_response(found[0] if found else {}, status=200 if found else 404)
        if path.startswith("/threads/"):
            found = [m for m in self.messages if m["threadId"] == path.split("/")[2]]
            return web.json_response({"messages": found}, status=200 if found else 404)
        if path == "/drafts" and request.method == "POST":
            message = (await request.json())["message"]
            raw = base64.urlsafe_b64decode(message["raw"])
            parsed = message_from_bytes(raw, policy=policy.default)
            headers = {k.replace("-", "_"): v for k, v in parsed.items()}
            self.formatted = parsed.get_body(["html"])
            self.add(
                parsed.get_body(["plain"]).get_content(), message["threadId"], ["DRAFT"], **headers
            )
            return web.json_response({"id": "d1"})
        raise AssertionError(f"unexpected call: {request.method} {path}")


@pytest_asyncio.fixture
async def fake():
    server_app = web.Application()
    server = FakeGmail()
    server_app.router.add_route("*", "/{path:.*}", server.handle)
    async with TestServer(server_app) as running:
        server.url = str(running.make_url("")).rstrip("/")
        yield server


@pytest_asyncio.fixture
async def gmail(fake, settings):
    config = EmailSettings(**{**settings.model_dump(), **CLIENT}, gmail_refresh_token="refresh")
    async with aiohttp.ClientSession() as session:
        client = Gmail(session, config, "refresh", fake.url, f"{fake.url}/token")
        await client.connect()
        yield client


async def test_a_question_becomes_a_draft_in_its_conversation(queue, settings, fake, gmail):
    fake.add("An old email")
    await for_email(queue, gmail.address)
    watcher = EmailWatcher(queue, gmail)
    await watcher.take_new()
    fake.add("What does it cost?")
    model = ScriptedModel(steps=["write_draft"], args={"body": "Dix euros, ça va ? [date]"})
    stop = asyncio.Event()
    watching = asyncio.create_task(watcher.serve(stop, 0.05, 0.05))

    async def drafted():
        return fake.drafts

    async with serving(make_worker(queue, settings, model)):
        await until(drafted, 15)
        await asyncio.sleep(0.3)
    stop.set()
    await watching
    [draft] = fake.drafts
    headers = {h["name"]: h["value"] for h in draft["payload"]["headers"]}
    assert (draft["threadId"], headers["To"]) == ("t1", "ann@customer.example")
    assert (headers["Subject"], headers["In-Reply-To"]) == ("Re: Prices", "<2@x>")
    assert gmail_module.body_text(draft["payload"]) == "Dix euros, ça va ? [date]"
    assert ACCESS.keys() == {tool.name for tool in email_tools(queue)} and INSTRUCTIONS


async def test_reading_pages_and_the_earlier_conversation(fake, gmail):
    _, bookmark = await gmail.new_emails(None)
    fake.add("First question")
    fake.add("My answer", labels=["SENT"], From="me@example.com")
    fake.add("<style>x{}</style><p>Second&nbsp;question</p>", html=True, List_Id="<l>")
    fake.add("Unfinished", labels=["DRAFT"])
    emails, later = await gmail.new_emails(bookmark)
    assert [e.body for e in emails] == ["First question", "Second question"]
    assert (emails[1].sender, emails[1].sender_name) == ("ann@customer.example", "Ann")
    assert "First question" in emails[1].earlier and "My answer" in emails[1].earlier
    assert "Unfinished" not in emails[1].earlier and "FILE" not in emails[1].body
    assert ("List-Id", "<l>") in emails[1].headers
    assert (await gmail.new_emails(later))[0] == []


async def test_forgotten_history_falls_back_to_dates(fake, gmail):
    _, bookmark = await gmail.new_emails(None)
    fake.add("Hello")
    fake.forgotten = 1
    emails, later = await gmail.new_emails(bookmark)
    assert [e.body for e in emails] == ["Hello"]
    assert later.startswith("1 ")


async def test_repeating_a_save_leaves_one_draft(fake, gmail):
    email = fake.add("Hi")
    await gmail.save_draft("t1", email, "Hello\n\nMe")
    await gmail.save_draft("t1", email, "Hello\n\nMe")
    assert len(fake.drafts) == 1


async def test_a_draft_with_a_list_looks_like_one(fake, gmail):
    email = fake.add("Hi")
    await gmail.save_draft("t1", email, "**Two** sizes:\n\n- small\n- large")
    await gmail.save_draft("t1", email, "**Two** sizes:\n\n- small\n- large")
    [draft] = fake.drafts
    assert "**" not in gmail_module.body_text(draft["payload"])
    assert "<li>small</li>" in fake.formatted.get_content()


@pytest.mark.parametrize("label", ["DRAFT", "SENT"])
async def test_the_owners_own_reply_comes_first(fake, gmail, label):
    email = fake.add("Hi")
    fake.add("I am on it", labels=[label])
    with pytest.raises(OwnerIsAnswering):
        await gmail.save_draft("t1", email, "Hello")


async def test_finding_what_was_sent(fake, gmail):
    fake.add("Older reply", labels=["SENT"])
    email = fake.add("Hi")
    assert await gmail.sent_reply("t1", email) is None
    fake.add("The reply", labels=["SENT"])
    assert await gmail.sent_reply("t1", email) == "The reply"


async def test_an_email_cannot_add_headers_to_the_draft(fake, gmail):
    email = fake.add("Hi", Subject="Hi\r\nBcc: evil@x.example", Reply_To="a@x.example\r\nCc: b@x")
    await gmail.save_draft("t1", email, "Hello")
    names = {h["name"].lower() for h in fake.drafts[0]["payload"]["headers"]}
    assert not names & {"bcc", "cc"}


async def test_an_expired_token_is_renewed_and_a_dead_sign_in_is_named(fake, gmail):
    fake.token = "token-2"
    await gmail.connect()
    fake.token = "token-3"
    fake.refresh_works = False
    with pytest.raises(SignInExpired, match="gmail-login"):
        await gmail.connect()


async def test_signing_in(fake, capsys):
    port = unused_port()
    config = GmailClientSettings(**CLIENT)
    task = asyncio.create_task(login(config, "127.0.0.1", port, f"{fake.url}/token"))
    while "https://" not in (shown := capsys.readouterr().out):
        await asyncio.sleep(0.02)
    query = parse_qs(urlsplit(shown.split()[-1]).query)
    async with aiohttp.ClientSession() as session:
        async with session.get(query["redirect_uri"][0], params={"code": "c"}) as refused:
            assert refused.status == 400
        good = {"code": "c", "state": query["state"][0]}
        async with session.get(query["redirect_uri"][0], params=good) as accepted:
            assert "Signed in" in await accepted.text()
    assert await task == "refresh"
    assert fake.calls[-1][1]["code"] == "c" and "code_verifier" in fake.calls[-1][1]


def test_html_text():
    assert html_text("<p>a<br>b</p><script>no</script><div>c &amp; d</div>") == "a\nb\nc & d"


def test_nothing_here_can_send():
    source = open(gmail_module.__file__).read()
    assert "/send" not in source and "smtplib" not in source


async def test_catching_up_keeps_what_was_read_when_gmail_limits_calls(
    queue, fake, gmail, monkeypatch
):
    monkeypatch.setattr(gmail_module, "BATCH", 3)
    monkeypatch.setattr(gmail_module, "WAITS", ())
    await for_email(queue, gmail.address)
    watcher = EmailWatcher(queue, gmail)
    await watcher.take_new()
    for number in range(8):
        fake.add(f"Question {number}", thread=f"t{number}")

    async def taken():
        async with queue.pool.connection() as conn:
            cur = await conn.execute("select message_id from emails order by seq")
            return [row["message_id"] for row in await cur.fetchall()]

    fake.calls_left = 12
    with pytest.raises(gmail_module.GmailError):
        while await watcher.take_new():
            pass
    assert await taken() == ["m1", "m2", "m3"]

    # From there on, with a wait each time Gmail asks for it.
    waited = []

    async def wait(seconds):
        waited.append(seconds)
        fake.calls_left = 5

    monkeypatch.setattr(gmail_module, "WAITS", (5, 10))
    monkeypatch.setattr(gmail_module.asyncio, "sleep", wait)
    before = len(fake.calls)
    while await watcher.take_new():
        pass
    assert await taken() == [f"m{number}" for number in range(1, 9)]
    assert waited and ("GET", "/messages/m1") not in fake.calls[before:]


async def test_an_unfinished_catch_up_does_not_forget_the_rest(gmail, fake, monkeypatch):
    monkeypatch.setattr(gmail_module, "BATCH", 1)
    fake.add("One")
    fake.add("Two")
    emails, bookmark = await gmail.new_emails("0 1000")
    assert [email.message_id for email in emails] == ["m1"] and bookmark == "1 1000"
    emails, bookmark = await gmail.new_emails(bookmark)
    assert [email.message_id for email in emails] == ["m2"]


async def test_each_person_can_connect_an_inbox(queue, settings, fake, monkeypatch):
    sign_ins = SignIns(queue.pool, Fernet.generate_key().decode(), None)
    config = EmailSettings(**{**settings.model_dump(), **CLIENT}, gmail_refresh_token="refresh")
    await for_email(queue, "sam@acme.test")
    await sign_ins.forget("sam@acme.test")
    opened = []
    stop = asyncio.Event()

    async def watched():
        async with queue.pool.connection() as conn:
            cur = await conn.execute("select requested_by from runs order by seq")
            return [row["requested_by"] for row in await cur.fetchall()]

    async with aiohttp.ClientSession() as session:

        def connect(token):
            opened.append(token)
            return Gmail(session, config, token, fake.url, f"{fake.url}/token")

        inboxes = Inboxes(queue, connect, sign_ins)
        task = asyncio.create_task(inboxes.serve(stop, 0.1, 0.1))
        await asyncio.sleep(0.3)
        assert opened == []
        await sign_ins.save("sam@acme.test", "me@example.com", {"refresh_token": "r1"}, GMAIL)

        async def started():
            async with queue.pool.connection() as conn:
                return await (await conn.execute("select 1 from mailboxes")).fetchone()

        await until(started, 5)
        fake.add("Hello?")
        await until(watched, 5)
        # The inbox belongs to this person, whatever its own address is.
        assert await watched() == ["sam@acme.test"] and opened == ["r1"]

        await sign_ins.forget("sam@acme.test", GMAIL)
        await asyncio.sleep(0.5)
        fake.add("Still there?")
        await asyncio.sleep(0.5)
        assert len(await watched()) == 1
        stop.set()
        await task


async def test_signing_in_keeps_the_token_encrypted(
    queue, settings, fake, monkeypatch, capsys, database_url
):
    key = Fernet.generate_key().decode()
    for name, value in CLIENT.items():
        monkeypatch.setenv(f"LOOP_{name.upper()}", value)
    monkeypatch.setenv("LOOP_DATABASE_URL", database_url)
    monkeypatch.setenv("LOOP_ENCRYPTION_KEY", key)

    async def signed_in(*_):
        return "r1"

    monkeypatch.setattr(cli, "login", signed_in)
    monkeypatch.setattr(
        cli,
        "Gmail",
        lambda session, config, token: Gmail(session, config, token, fake.url, f"{fake.url}/token"),
    )
    await cli.login_gmail("127.0.0.1", 0, None)
    assert "is connected for" in (said := capsys.readouterr().out) and "r1" not in said
    sign_ins = SignIns(queue.pool, key, None)
    assert list((await sign_ins.inboxes()).values()) == ["r1"]
    async with queue.pool.connection() as conn:
        row = await (await conn.execute("select secret from sign_ins")).fetchone()
    assert b"refresh_token" not in bytes(row["secret"])


async def test_a_reply_that_goes_elsewhere_is_pointed_out(fake, gmail):
    same = fake.add("Hi", Reply_To="help@customer.example")
    other = fake.add("Hi", thread="t2", Reply_To="eve@evil.example")
    await gmail.save_draft("t1", same, "Hello")
    await gmail.save_draft("t2", other, "Hello")
    await gmail.save_draft("t2", other, "Hello")  # Still leaves one draft.
    first, second = [body_text(draft["payload"]) for draft in fake.drafts]
    assert first == "Hello"
    assert second.startswith("[Check") and "eve@evil.example" in second.splitlines()[0]
