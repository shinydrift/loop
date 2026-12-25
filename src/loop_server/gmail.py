"""Gmail: reads new mail, saves drafts, and sees what was sent. It has no code that sends."""

import asyncio
import base64
import hashlib
import html
import logging
import re
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import parseaddr
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from loop_server.config import GmailClientSettings
from loop_server.db import RunQueue
from loop_server.email import Email, EmailWatcher, OwnerIsAnswering
from loop_server.signin import SignIns

log = logging.getLogger(__name__)

API = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"
LOGIN_URL = "https://accounts.google.com/o/oauth2/v2/auth"

# Google has no permission for drafts alone: "compose" would also allow sending. This file
# is the only one that holds the access token, so keep it free of any send call.
SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
)

# After a long pause, read this many emails at a time, so that the bookmark moves in between.
BATCH = 20
# Gmail limits the calls per minute, so these add up to more than one.
WAITS = (5, 10, 20, 30)


class GmailError(Exception):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(f"Gmail answered {status}: {text[:500]}")
        self.status = status


class SignInExpired(Exception):
    """Google no longer accepts the refresh token."""


class Gmail:
    """A Mailbox (see email.py). Its bookmark is "<Gmail history id> <time in seconds>"."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        settings: GmailClientSettings,
        refresh_token: str,
        api: str = API,
        token_url: str = TOKEN_URL,
    ) -> None:
        self.session = session
        self.settings = settings
        self.refresh_token = refresh_token
        self.api = api
        self.token_url = token_url
        self.address = ""
        self._token = ""
        self._token_ends = 0.0
        self._token_lock = asyncio.Lock()

    async def connect(self) -> None:
        self.address = (await self._call("GET", "profile"))["emailAddress"]

    async def new_emails(self, bookmark: str | None) -> tuple[list[Email], str]:
        now = int(time.time())
        if bookmark is None:
            return [], f"{(await self._call('GET', 'profile'))['historyId']} {now}"
        history_id, checked_at = bookmark.split()
        try:
            ids, history_id, complete = await self._added_since(history_id)
            if not complete:
                now = checked_at  # The date search must still find the rest.
        except GmailError as error:
            if error.status != 404:
                raise
            # Gmail forgets old history. Look by date instead, from a little earlier, as
            # emails that were already taken are recognised by their id.
            history_id = (await self._call("GET", "profile"))["historyId"]
            ids = await self._arrived_since(int(checked_at) - 600)
        emails = [email for id in ids if (email := await self._read(id))]
        emails.sort(key=lambda email: email.received_at)
        return emails, f"{history_id} {now}"

    async def _added_since(self, history_id: str) -> tuple[list[str], str, bool]:
        """The next emails, how far they go in the history, and whether that is all of it."""
        ids: dict[str, None] = {}
        query = {"startHistoryId": history_id, "historyTypes": "messageAdded", "labelId": "INBOX"}
        while True:
            page = await self._call("GET", "history", query)
            for record in page.get("history", []):
                for added in record.get("messagesAdded", []):
                    ids[added["message"]["id"]] = None
                if len(ids) >= BATCH:
                    return list(ids), record["id"], False
            if "nextPageToken" not in page:
                return list(ids), page["historyId"], True
            query["pageToken"] = page["nextPageToken"]

    async def _arrived_since(self, seconds: int) -> list[str]:
        ids: list[str] = []
        query = {"q": f"in:inbox after:{seconds}"}
        while True:
            page = await self._call("GET", "messages", query)
            ids += [message["id"] for message in page.get("messages", [])]
            if "nextPageToken" not in page:
                return ids
            query["pageToken"] = page["nextPageToken"]

    async def _read(self, message_id: str) -> Email | None:
        try:
            message = await self._call("GET", f"messages/{message_id}", {"format": "full"})
            if "INBOX" not in message.get("labelIds", []) or "DRAFT" in message["labelIds"]:
                return None
            thread = await self._thread(message["threadId"])
        except GmailError as error:
            if error.status == 404:  # Deleted in the meantime.
                return None
            raise
        name, sender = parseaddr(header(message, "From"))
        before = [
            f"{header(earlier, 'From')} wrote:\n{body_text(earlier['payload'])}"
            for earlier in thread
            if "DRAFT" not in earlier.get("labelIds", []) and when(earlier) < when(message)
        ]
        return Email(
            message_id=message_id,
            conversation=message["threadId"],
            sender=sender,
            sender_name=name,
            to=header(message, "To"),
            subject=header(message, "Subject"),
            received_at=datetime.fromtimestamp(when(message) / 1000, UTC),
            body=body_text(message["payload"]),
            earlier="\n\n".join(before),
            headers=[(h["name"], h["value"]) for h in message["payload"].get("headers", [])],
        )

    async def save_draft(self, conversation: str, message_id: str, body: str) -> None:
        thread = await self._thread(conversation)
        original = next(message for message in thread if message["id"] == message_id)
        for later in after(thread, original):
            labels = later.get("labelIds", [])
            if "DRAFT" in labels and same_text(body_text(later["payload"]), body):
                return  # Saved by an attempt that was cut off.
            if "DRAFT" in labels or "SENT" in labels:
                raise OwnerIsAnswering
        reply = make_reply(original, self.address, body)
        raw = base64.urlsafe_b64encode(reply.as_bytes()).decode()
        await self._call("POST", "drafts", json={"message": {"threadId": conversation, "raw": raw}})

    async def sent_reply(self, conversation: str, message_id: str) -> str | None:
        try:
            thread = await self._thread(conversation)
        except GmailError as error:
            if error.status == 404:
                return None
            raise
        original = next((message for message in thread if message["id"] == message_id), None)
        if original:
            for later in after(thread, original):
                if "SENT" in later.get("labelIds", []):
                    return body_text(later["payload"])
        return None

    async def _thread(self, conversation: str) -> list[dict[str, Any]]:
        thread = await self._call("GET", f"threads/{conversation}", {"format": "full"})
        return sorted(thread["messages"], key=when)

    async def _call(
        self, method: str, path: str, query: dict[str, str] | None = None, json: Any = None
    ) -> dict[str, Any]:
        waits, renewed = iter(WAITS), False
        while True:
            async with self.session.request(
                method,
                f"{self.api}/{path}",
                params=query,
                json=json,
                headers={"Authorization": f"Bearer {await self._access_token()}"},
            ) as response:
                if response.status < 400:
                    return await response.json()
                error = GmailError(response.status, await response.text())
            if error.status == 401 and not renewed:
                self._token_ends, renewed = 0, True
                continue
            # "rateLimitExceeded" or "userRateLimitExceeded". Nothing was done, so try it again.
            limited = error.status == 429 or (
                error.status == 403 and "ratelimitexceeded" in str(error).lower()
            )
            wait = next(waits, None) if limited else None
            if wait is None:
                raise error
            log.info("Gmail wants fewer calls; waiting %s seconds", wait)
            await asyncio.sleep(wait)

    async def _access_token(self) -> str:
        async with self._token_lock:
            if time.monotonic() >= self._token_ends:
                form = {
                    "client_id": self.settings.gmail_client_id,
                    "client_secret": self.settings.gmail_client_secret.get_secret_value(),
                    "refresh_token": self.refresh_token,
                    "grant_type": "refresh_token",
                }
                async with self.session.post(self.token_url, data=form) as response:
                    answer = await response.json()
                    if answer.get("error") == "invalid_grant":
                        raise SignInExpired("Google ended this sign-in. Run gmail-login again.")
                    if response.status >= 400:
                        raise GmailError(response.status, str(answer.get("error")))
                self._token = answer["access_token"]
                self._token_ends = time.monotonic() + answer["expires_in"] - 60
            return self._token


class Inboxes:
    """Watches the inbox in the settings and every one that a person connected."""

    def __init__(
        self,
        queue: RunQueue,
        connect: Callable[[str], Gmail],
        sign_ins: SignIns | None,
        fixed: str = "",
    ) -> None:
        self.queue = queue
        self.connect = connect
        self.sign_ins = sign_ins
        self.fixed = fixed

    async def serve(self, stop: asyncio.Event, check_seconds: float, poll_seconds: float) -> None:
        # By person and refresh token, so that signing in again starts anew.
        running: dict[tuple[str | None, str], tuple[str, asyncio.Event, asyncio.Task]] = {}
        try:
            while not stop.is_set():
                try:
                    wanted = await self._wanted()
                    for key in [key for key in running if key not in wanted]:
                        await self._end(running.pop(key))
                    for key in [key for key in wanted if key not in running]:
                        await self._begin(key, running, check_seconds, poll_seconds)
                except Exception:
                    log.exception("could not look up the inboxes; trying again")
                try:
                    async with asyncio.timeout(check_seconds):
                        await stop.wait()
                except TimeoutError:
                    pass
        finally:
            for watched in running.values():
                watched[1].set()
            await asyncio.gather(*(task for _, _, task in running.values()))

    async def _wanted(self) -> list[tuple[str | None, str]]:
        found = await self.sign_ins.inboxes() if self.sign_ins else {}
        return [*found.items(), *([(None, self.fixed)] if self.fixed else [])]

    async def _begin(self, key, running, check_seconds: float, poll_seconds: float) -> None:
        person, token = key
        gmail = self.connect(token)
        try:
            await gmail.connect()
        except Exception:
            log.exception("could not open the inbox of %s; trying again", person or "the settings")
            return
        if gmail.address in {address for address, _, _ in running.values()}:
            return  # Connected twice. Two watchers would only do the same work.
        stop = asyncio.Event()
        watcher = EmailWatcher(self.queue, gmail, person)
        task = asyncio.create_task(watcher.serve(stop, check_seconds, poll_seconds))
        running[key] = (gmail.address, stop, task)
        log.info("watching the inbox %s", gmail.address)

    async def _end(self, watched: tuple[str, asyncio.Event, asyncio.Task]) -> None:
        address, stop, task = watched
        stop.set()
        await task
        log.info("no longer watching the inbox %s", address)


def when(message: dict[str, Any]) -> int:
    return int(message["internalDate"])


def after(thread: list[dict[str, Any]], original: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in thread if when(m) >= when(original) and m["id"] != original["id"]]


def header(message: dict[str, Any], name: str) -> str:
    for item in message["payload"].get("headers", []):
        if item["name"].lower() == name.lower():
            # On one line, as a header with a line break could smuggle in another one.
            return " ".join(item["value"].split())
    return ""


def make_reply(original: dict[str, Any], address: str, body: str) -> EmailMessage:
    subject = header(original, "Subject")
    message_id = header(original, "Message-ID")
    reply = EmailMessage(policy=SMTP)
    reply["From"] = address
    reply["To"] = parseaddr(header(original, "Reply-To") or header(original, "From"))[1]
    reply["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if message_id:
        reply["In-Reply-To"] = message_id
        reply["References"] = f"{header(original, 'References')} {message_id}".strip()
    reply.set_content(body)
    return reply


def body_text(payload: dict[str, Any]) -> str:
    """The text of a message, from its plain part or else its HTML part."""
    found: dict[str, list[str]] = {"text/plain": [], "text/html": []}

    def walk(part: dict[str, Any]) -> None:
        data = part.get("body", {}).get("data")
        if data and not part.get("filename") and part.get("mimeType") in found:
            found[part["mimeType"]].append(decode(data))
        for child in part.get("parts", []):
            walk(child)

    walk(payload)
    if found["text/plain"]:
        return "\n".join(found["text/plain"]).strip()
    return html_text("\n".join(found["text/html"]))


def decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(errors="replace")


class _Text(HTMLParser):
    HIDDEN = ("style", "script", "head", "title")
    BREAKS = ("p", "div", "br", "tr", "li", "h1", "h2", "h3", "blockquote")

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self.hidden += tag in self.HIDDEN
        if tag in self.BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        self.hidden -= tag in self.HIDDEN and self.hidden > 0

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_text(source: str) -> str:
    parser = _Text()
    parser.feed(source)
    parser.close()
    return re.sub(r"\s*\n\s*", "\n", "".join(parser.parts)).strip()


def same_text(one: str, other: str) -> bool:
    return one.split() == other.split()


async def login(
    settings: GmailClientSettings,
    host: str,
    port: int,
    token_url: str = TOKEN_URL,
) -> str:
    """Have the owner sign in to Google in a browser. Returns a refresh token."""
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    redirect = f"http://127.0.0.1:{port}"
    result: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def callback(request: web.Request) -> web.Response:
        # Only the browser that was sent to Google knows the state.
        if not secrets.compare_digest(request.query.get("state", ""), state) or result.done():
            return web.Response(status=400, text="This is not the sign-in that was started.")
        try:
            result.set_result(await redeem(request.query))
        except Exception as error:
            result.set_exception(error)
            return web.Response(text=f"Sign-in failed: {error}")
        return web.Response(text="Signed in. You can close this page and return to the terminal.")

    async def redeem(query: Any) -> str:
        if "code" not in query:
            raise RuntimeError(html.escape(query.get("error", "no code")))
        form = {
            "client_id": settings.gmail_client_id,
            "client_secret": settings.gmail_client_secret.get_secret_value(),
            "code": query["code"],
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect,
        }
        async with (
            aiohttp.ClientSession(trust_env=True) as session,
            session.post(token_url, data=form) as response,
        ):
            answer = await response.json()
        if "refresh_token" not in answer:
            raise RuntimeError(f"Google gave no token: {answer.get('error', 'no reason')}")
        if missing := set(SCOPES) - set(answer.get("scope", "").split()):
            raise RuntimeError(f"Please tick every permission. Missing: {', '.join(missing)}")
        return answer["refresh_token"]

    app = web.Application()
    app.router.add_get("/", callback)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    query = {
        "client_id": settings.gmail_client_id,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "code_challenge": challenge.decode().rstrip("="),
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
    }
    print(f"Open this address in a browser on this computer:\n\n{LOGIN_URL}?{urlencode(query)}\n")
    try:
        return await result
    finally:
        await runner.cleanup()
