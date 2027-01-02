"""Outlook: reads new mail, saves drafts, and sees what was sent, through Microsoft Graph.

The sign-in does not allow sending, and this has no code for it. It must stay that way.
"""

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any

import aiohttp

from loop_server.email import (
    LITTLE_EDITING,
    Attachment,
    Email,
    EmailGone,
    OwnerIsAnswering,
    match,
    own_words,
    with_warning,
)
from loop_server.formats import for_email
from loop_server.gmail import LOGO_BYTES, html_text
from loop_server.microsoft import API, addresses_in
from loop_server.received import NotFetched

log = logging.getLogger(__name__)

# Before the bookmarks of this service. An inbox can have moved here from another one.
MARK = "outlook"
# Ids that stay the same when a message is moved to another folder.
PREFER = 'IdType="ImmutableId"'
WAITS = (5, 10, 20, 30)
# What Graph answers when it has forgotten where a bookmark was.
FORGOTTEN = ("syncstatenotfound", "syncstateinvalid", "resyncrequired")
OF_A_MESSAGE = (
    "id,conversationId,from,replyTo,toRecipients,subject,receivedDateTime,body,isDraft,"
    "parentFolderId"
)


class OutlookError(Exception):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(f"Outlook answered {status}: {text[:500]}")
        self.status = status
        self.text = text


class Outlook:
    """A Mailbox (see email.py). Its bookmark is "outlook <time in seconds> <address of Graph>"."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: Callable[[], Awaitable[str]],
        api: str = API,
    ) -> None:
        """token: gives an access token that works now."""
        self.session = session
        self.token = token
        self.api = api
        self.address = ""
        self._sent_folder = ""

    async def connect(self) -> None:
        account = await self._call("GET", "me", {"$select": "mail,userPrincipalName"})
        self.address = addresses_in(account)[0]
        folder = await self._call("GET", "me/mailFolders/sentitems", {"$select": "id"})
        self._sent_folder = folder["id"]

    async def new_emails(self, bookmark: str | None) -> tuple[list[Email], str]:
        now = int(time.time())
        mark, _, rest = (bookmark or "").partition(" ")
        if mark != MARK:
            _, link = await self._added(self._since(now))
            return [], f"{MARK} {now} {link}"
        checked_at, _, link = rest.partition(" ")
        try:
            ids, link = await self._added(link)
        except OutlookError as error:
            known = any(reason in error.text.lower() for reason in FORGOTTEN)
            if error.status != 410 and not known:
                raise
            # Look by date instead, from a little earlier, as emails that were already taken are
            # recognised by their id.
            ids, link = await self._added(self._since(int(checked_at) - 600))
        emails = [email for id in ids if (email := await self._read(id))]
        emails.sort(key=lambda email: email.received_at)
        return emails, f"{MARK} {now} {link}"

    def _since(self, seconds: int) -> str:
        moment = datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return (
            f"{self.api}/me/mailFolders/inbox/messages/delta?changeType=created&$select=id"
            f"&$filter=receivedDateTime+ge+{moment}"
        )

    async def _added(self, link: str) -> tuple[list[str], str]:
        """All that came into the inbox, and where to go on. In no order, so read all of it."""
        ids: dict[str, None] = {}
        while True:
            page = await self._call("GET", link)
            for message in page["value"]:
                if "@removed" not in message:
                    ids[message["id"]] = None
            if "@odata.nextLink" not in page:
                return list(ids), page["@odata.deltaLink"]
            link = page["@odata.nextLink"]

    async def _read(self, message_id: str) -> Email | None:
        query = {"$select": f"{OF_A_MESSAGE},internetMessageHeaders,hasAttachments"}
        try:
            message = await self._call("GET", f"me/messages/{message_id}", query)
        except OutlookError as error:
            if error.status == 404:  # Deleted in the meantime.
                return None
            raise
        if message.get("isDraft"):
            return None
        before = [
            f"{_written(earlier.get('from'))} wrote:\n{body_text(earlier)}"
            for earlier in await self._conversation(message["conversationId"])
            if not earlier.get("isDraft") and when(earlier) < when(message)
        ]
        name, sender = _person(message.get("from"))
        return Email(
            message_id=message_id,
            conversation=message["conversationId"],
            sender=sender,
            sender_name=name,
            to=", ".join(_written(one) for one in message.get("toRecipients") or ()),
            subject=" ".join((message.get("subject") or "").split()),
            received_at=when(message),
            body=body_text(message),
            earlier="\n\n".join(before),
            headers=[(h["name"], h["value"]) for h in message.get("internetMessageHeaders") or ()],
            attachments=await self._attachments(message) if message.get("hasAttachments") else (),
        )

    async def _attachments(self, message: dict[str, Any]) -> list[Attachment]:
        """The files of a message, but not the small pictures in the signatures of companies."""
        found = []
        query = {"$select": "id,name,size,contentType,isInline"}
        for one in await self._all(f"me/messages/{message['id']}/attachments", query):
            size = one.get("size") or 0
            is_picture = (one.get("contentType") or "").startswith("image/")
            is_logo = one.get("isInline") and is_picture and size < LOGO_BYTES
            # The other kinds are links, and messages inside the message.
            is_file = one.get("@odata.type") == "#microsoft.graph.fileAttachment"
            if is_file and one.get("name") and not is_logo:
                found.append(Attachment(one["name"], size, one["id"]))
        return found

    async def attachment(self, message_id: str, attachment: Attachment) -> bytes:
        try:
            path = f"me/messages/{message_id}/attachments/{attachment.id}/$value"
            return await self._call("GET", path, as_bytes=True)
        except OutlookError as error:
            log.warning("could not fetch an attachment: %s", error)
            raise NotFetched("Outlook did not give it out") from None

    async def save_draft(self, conversation: str, message_id: str, body: str) -> None:
        messages = await self._conversation(conversation)
        original = next((one for one in messages if one["id"] == message_id), None)
        if original is None:
            raise EmailGone
        sender = _person(original.get("from"))[1]
        to = _person(next(iter(original.get("replyTo") or ()), original.get("from")))[1]
        body = with_warning(sender, to, body)
        text, formatted = for_email(body)
        for later in _after(messages, original):
            there = rich_text(later)
            # Outlook can have put the email that it answers under it.
            own = own_words(there, sender, body_text(original))
            likeness = max(match(text, there), match(text, own))
            if later.get("isDraft") and likeness >= LITTLE_EDITING:
                await self._address(later, to)
                return  # Saved by an attempt that was cut off.
            if later.get("isDraft") or self._is_own(later):
                raise OwnerIsAnswering
        content = {"contentType": "html", "content": formatted}
        if not formatted:
            content = {"contentType": "text", "content": text}
        path = f"me/messages/{message_id}/createReply"
        try:
            draft = await self._call("POST", path, json={"message": {"body": content}})
        except OutlookError as error:
            if error.status == 404:
                raise EmailGone from None
            raise
        await self._address(draft, to)

    async def _address(self, draft: dict[str, Any], to: str) -> None:
        """Have the draft go to this address alone, which is the one that a warning names."""
        now = [_person(one)[1].lower() for one in draft.get("toRecipients") or ()]
        if now != [to.lower()]:
            recipients = [{"emailAddress": {"address": to}}]
            await self._call(
                "PATCH", f"me/messages/{draft['id']}", json={"toRecipients": recipients}
            )

    async def sent_reply(self, conversation: str, message_id: str) -> str | None:
        messages = await self._conversation(conversation)
        original = next((one for one in messages if one["id"] == message_id), None)
        for later in _after(messages, original) if original else ():
            if not later.get("isDraft") and self._is_own(later):
                return rich_text(later)
        return None

    def _is_own(self, message: dict[str, Any]) -> bool:
        """Whether the owner sent it, also from another address of theirs."""
        is_from_here = _person(message.get("from"))[1].lower() == self.address.lower()
        return is_from_here or message.get("parentFolderId") == self._sent_folder

    async def _conversation(self, conversation: str) -> list[dict[str, Any]]:
        """Its messages in all folders, oldest first. Graph cannot sort them with this filter."""
        quoted = conversation.replace("'", "''")
        query = {"$filter": f"conversationId eq '{quoted}'", "$select": OF_A_MESSAGE, "$top": "50"}
        return sorted(await self._all("me/messages", query), key=when)

    async def _all(self, path: str, query: dict[str, str]) -> list[dict[str, Any]]:
        page = await self._call("GET", path, query)
        found = page["value"]
        while "@odata.nextLink" in page:
            page = await self._call("GET", page["@odata.nextLink"])
            found += page["value"]
        return found

    async def _call(
        self,
        method: str,
        path: str,
        query: dict[str, str] | None = None,
        json: Any = None,
        as_bytes: bool = False,
    ) -> Any:
        """path: may be a whole address, if Graph gave it."""
        url = path
        if not path.startswith(f"{self.api}/"):
            if "://" in path:
                raise OutlookError(0, "an address that is not Graph's")
            url = f"{self.api}/{path}"
        waits = iter(WAITS)
        while True:
            headers = {"Authorization": f"Bearer {await self.token()}", "Prefer": PREFER}
            async with self.session.request(
                method, url, params=query, json=json, headers=headers
            ) as reply:
                if reply.status < 400:
                    return await (reply.read() if as_bytes else reply.json())
                error = OutlookError(reply.status, await reply.text())
                asked = reply.headers.get("Retry-After", "")
            # Nothing was done, so try it again.
            wait = next(waits, None) if error.status == 429 else None
            if wait is None:
                raise error
            wait = max(wait, min(int(asked), 120)) if asked.isdecimal() else wait
            log.info("Outlook wants fewer calls; waiting %s seconds", wait)
            await asyncio.sleep(wait)


def when(message: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(message["receivedDateTime"])


def _after(messages: list[dict[str, Any]], original: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in messages if when(m) >= when(original) and m["id"] != original["id"]]


def _person(one: dict[str, Any] | None) -> tuple[str, str]:
    """Name and address."""
    found = (one or {}).get("emailAddress") or {}
    name, address = (" ".join((found.get(key) or "").split()) for key in ("name", "address"))
    return ("" if name == address else name), address


def _written(one: dict[str, Any] | None) -> str:
    name, address = _person(one)
    return f"{name} <{address}>" if name else address


def body_text(message: dict[str, Any]) -> str:
    body = message.get("body") or {}
    content = body.get("content") or ""
    return html_text(content) if body.get("contentType") == "html" else content.strip()


def rich_text(message: dict[str, Any]) -> str:
    """Like body_text, but with lists and emphasis written as for_email() writes them in plain text,
    so that a reply can be compared with its draft."""
    body = message.get("body") or {}
    if body.get("contentType") != "html":
        return body_text(message)
    parser = _Rich()
    parser.feed(body.get("content") or "")
    parser.close()
    text = re.sub(r"[ \t\xa0]+", " ", "".join(parser.parts))
    return re.sub(r"\s*\n\s*", "\n", text).strip()


class _Rich(HTMLParser):
    HIDDEN = ("style", "script", "head", "title")
    BREAKS = ("p", "div", "br", "tr", "li", "h1", "h2", "h3", "blockquote", "ul", "ol")
    MARKS = {"b": "*", "strong": "*", "i": "_", "em": "_", "s": "~", "strike": "~", "del": "~"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0
        # The number of the next item of each open list, or None without numbers.
        self.lists: list[int | None] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self.hidden += tag in self.HIDDEN
        if tag in self.BREAKS:
            self.parts.append("\n")
        if tag in ("ul", "ol"):
            start = dict(attrs).get("start") or "1"
            first = int(start) if start.isdecimal() else 1
            self.lists.append(first if tag == "ol" else None)
        elif tag == "li" and self.lists:
            number = self.lists[-1]
            self.parts.append("- " if number is None else f"{number}. ")
            if number is not None:
                self.lists[-1] = number + 1
        self.parts.append(self.MARKS.get(tag, ""))

    def handle_endtag(self, tag: str) -> None:
        self.hidden -= tag in self.HIDDEN and self.hidden > 0
        if tag in ("ul", "ol") and self.lists:
            self.lists.pop()
        if tag in ("ul", "ol", "p", "div"):
            self.parts.append("\n")
        self.parts.append(self.MARKS.get(tag, ""))

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(re.sub(r"\s+", " ", data))
