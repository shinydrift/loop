"""Watches an inbox and drafts replies for a person to review. Nothing here can send.

The agent never touches the mailbox. It only writes text to the database, and this code
decides which email a draft answers and puts it in the mailbox.
"""

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from importlib.resources import files
from typing import Protocol
from uuid import UUID, uuid4

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg.rows import dict_row

from loop_server import received
from loop_server.custom import CustomAgents
from loop_server.db import RunQueue, clean, insert_run, note_outside_text
from loop_server.formats import for_email
from loop_server.guard import Access, current_run_id
from loop_server.memory import learn_from
from loop_server.received import plain_name

log = logging.getLogger(__name__)

# The agent without anyone's wishes, for scoring and for runs from before each inbox had its own.
# What runs from before every agent had versions say, and the cases for scoring.
AGENT = "email"
# What holds for every agent that a new email starts. Its job comes after that.
INSTRUCTIONS = (files("loop_server") / "email_instructions.md").read_text()
# An example of a job, for scoring and to begin with.
JOB = (files("loop_server") / "email_job.md").read_text()

# Unless an admin gives it more, an email that tricks the agent can at worst produce a bad draft.
ACCESS = {"write_draft": Access.ALLOW, "skip_email": Access.ALLOW}

# A sent reply this close to its draft counts as "little or no editing".
LITTLE_EDITING = 0.9

# Why a draft was not needed after all. Any other reason in the database, for an email that the
# agent saw, is in the agent's words, and so perhaps in those of a stranger.
NEWER_FOLLOWED = "a newer email followed"
OWNER_WAS_FIRST = "the owner answered first"
EMAIL_IS_GONE = "the email was deleted"
CODE_REASONS = (NEWER_FOLLOWED, OWNER_WAS_FIRST, EMAIL_IS_GONE)

MAX_BODY = 20_000
MAX_EARLIER = 40_000


@dataclass(frozen=True)
class Attachment:
    name: str
    size: int
    # What the email service calls it.
    id: str = ""
    # If it came along with the email.
    data: bytes | None = None


@dataclass(frozen=True)
class Email:
    message_id: str
    conversation: str
    sender: str  # the address alone
    sender_name: str
    to: str
    subject: str
    received_at: datetime
    body: str
    # The conversation before this email, oldest first.
    earlier: str = ""
    headers: Sequence[tuple[str, str]] = ()
    # Of this email alone, and not of those before it.
    attachments: Sequence[Attachment] = ()


class OwnerIsAnswering(Exception):
    """The owner already answered this email, or has begun to."""


class EmailGone(Exception):
    """The email that a draft answers is not in the mailbox any more."""


class Mailbox(Protocol):
    """What an email service has to offer. Give it no way to send."""

    address: str

    async def new_emails(self, bookmark: str | None) -> tuple[list[Email], str]:
        """Emails that arrived in the inbox since the bookmark, oldest first, and a new bookmark.

        With no bookmark, return no emails: the agent starts with what arrives from now on.
        """
        ...

    async def attachment(self, message_id: str, attachment: Attachment) -> bytes:
        """What is in it. Raises NotFetched if it cannot be had."""
        ...

    async def save_draft(self, conversation: str, message_id: str, body: str) -> None:
        """Save a draft reply to the sender of a message, in its conversation.

        Repeating a call must not leave a second draft. Raises OwnerIsAnswering if the owner
        sent or began a reply first, and EmailGone if the message was deleted.
        """
        ...

    async def sent_reply(self, conversation: str, message_id: str) -> str | None:
        """The text of the owner's first reply after a message, if there is one."""
        ...


def why_automatic(email: Email, address: str) -> str | None:
    """Why this email needs no reply, for mail that no person wrote by hand."""
    headers = {name.lower(): value.strip().lower() for name, value in email.headers}
    if email.sender.lower() == address.lower():
        return "sent by the owner"
    if headers.get("auto-submitted", "no") != "no":
        return "automatic message"
    if "list-id" in headers or "list-unsubscribe" in headers:
        return "mailing list"
    if headers.get("precedence") in ("bulk", "list", "junk"):
        return "bulk mail"
    if re.match(r"(no|do-?not)[-_.]?reply|mailer-daemon@|postmaster@", email.sender.lower()):
        return "sender takes no replies"
    return None


def prompt(email: Email) -> str:
    # As JSON, text in an email cannot pretend to be the end of the email.
    content = {
        "from": f"{email.sender_name} <{email.sender}>".strip(),
        "to": email.to,
        "subject": email.subject,
        "received": email.received_at.isoformat(timespec="minutes"),
        "body": email.body[:MAX_BODY],
        "earlier_in_conversation": email.earlier[-MAX_EARLIER:],
    }
    if email.attachments:
        content["attachments"] = [plain_name(one.name) for one in email.attachments]
    if len(email.body) > MAX_BODY or len(email.earlier) > MAX_EARLIER:
        content["note"] = "Parts of this were too long and were cut."
    return f"New email:\n{json.dumps(content, ensure_ascii=False, indent=1)}"


class EmailWatcher:
    def __init__(self, queue: RunQueue, mailbox: Mailbox, person: str | None = None) -> None:
        self.queue = queue
        self.mailbox = mailbox
        # Whose notes shape the drafts. Usually their address is that of the inbox.
        self.person = person or mailbox.address
        self.agents = CustomAgents(queue.pool)

    async def serve(self, stop: asyncio.Event, check_seconds: float, poll_seconds: float) -> None:
        """Check the inbox every check_seconds, and save finished drafts as they come."""

        async def repeat(work, seconds: float) -> None:
            while not stop.is_set():
                pause = seconds
                try:
                    while await work():
                        pass
                except Exception:
                    log.exception("could not reach the mailbox or database; trying again")
                    pause = max(seconds, 5)
                try:
                    async with asyncio.timeout(pause):
                        await stop.wait()
                except TimeoutError:
                    pass

        await asyncio.gather(
            repeat(self.take_new, check_seconds),
            repeat(self.file_draft, poll_seconds),
            repeat(self.check_sent, check_seconds),
        )

    async def take_new(self) -> bool:
        """Queue a run for each new email that may need a reply. Says whether there was any."""
        address = self.mailbox.address
        agent = await self.agents.of_inbox(self.person)
        if agent and agent.trouble:  # It said that the inbox is not connected.
            await self.agents.set_trouble(agent, None)
        agent = None if agent and agent.paused else agent
        async with self.queue.pool.connection() as conn:
            cur = await conn.execute(
                "select bookmark from mailboxes where address = %s", (address,)
            )
            row = await cur.fetchone()
        old = row["bookmark"] if row else None
        # Without an agent, the bookmark still moves on. So one that is added again or resumed
        # starts with what arrives from then on.
        emails, new = await self.mailbox.new_emails(old if agent else None)
        async with self.queue.pool.connection() as conn, conn.transaction():
            # Moving the bookmark and queueing the work happen together or not at all. If
            # another watcher moved it first, that one has these emails.
            if old is None:
                cur = await conn.execute(
                    "insert into mailboxes (address, bookmark, person) values (%s, %s, %s) "
                    "on conflict do nothing",
                    (address, new, self.person),
                )
            else:
                cur = await conn.execute(
                    "update mailboxes set bookmark = %s, person = %s "
                    "where address = %s and bookmark = %s",
                    (new, self.person, address, old),
                )
            if cur.rowcount == 0:
                return False
            for email in emails:
                await self._take(conn, email, agent.key)
        return bool(emails)

    async def _take(self, conn, email: Email, agent: str) -> None:
        address = self.mailbox.address
        reason = why_automatic(email, address)
        cur = await conn.execute(
            """
            insert into emails (id, mailbox, message_id, conversation, sender, subject,
                                received_at, skip_reason)
            values (%s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (mailbox, message_id) do nothing returning id
            """,
            (
                uuid4(),
                self.mailbox.address,
                email.message_id,
                email.conversation,
                clean(email.sender),
                clean(email.subject),
                email.received_at,
                reason,
            ),
        )
        row = await cur.fetchone()
        if row is None or reason:
            return
        # A thread of its own, so that nothing from one email reaches the reply to another.
        run = await insert_run(
            conn, uuid4(), prompt(email), f"email:{row['id']}", self.person, agent=agent
        )
        await note_outside_text(conn, run.id)
        await received.save(conn, run.id, await received.fetch_all(self._wanted(email)))
        await conn.execute("update emails set run_id = %s where id = %s", (run.id, row["id"]))

    def _wanted(self, email: Email) -> list[received.Wanted]:
        def one(attachment: Attachment) -> received.Wanted:
            async def fetch(most: int) -> bytes:
                return await self.mailbox.attachment(email.message_id, attachment)

            return received.Wanted(attachment.name, attachment.size, fetch)

        return [one(attachment) for attachment in email.attachments]

    async def file_draft(self) -> bool:
        """Put one finished draft in the mailbox. Says whether there was one."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(
                """
                select e.id, e.conversation, e.message_id, e.draft,
                       exists (select 1 from emails newer
                               where newer.mailbox = e.mailbox and newer.seq > e.seq
                                 and newer.conversation = e.conversation) as outdated
                from emails e join runs r on r.id = e.run_id
                where e.mailbox = %s and r.status = 'succeeded' and e.draft is not null
                  and e.skip_reason is null and e.filed_at is null
                order by e.seq limit 1 for update of e skip locked
                """,
                (self.mailbox.address,),
            )
            email = await cur.fetchone()
            if email is None:
                return False
            if email["outdated"]:
                # The newer email gets a draft that takes both into account.
                await conn.execute(
                    "update emails set skip_reason = %s where id = %s",
                    (NEWER_FOLLOWED, email["id"]),
                )
                return True
            try:
                await self.mailbox.save_draft(
                    email["conversation"], email["message_id"], email["draft"]
                )
                done, values = "filed_at = now()", ()
            except OwnerIsAnswering:
                done, values = "skip_reason = %s", (OWNER_WAS_FIRST,)
            except EmailGone:
                done, values = "skip_reason = %s", (EMAIL_IS_GONE,)
            await conn.execute(f"update emails set {done} where id = %s", (*values, email["id"]))
            return True

    async def check_sent(self) -> bool:
        """See what became of one saved draft. Says whether there was one to check."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                select e.id, e.conversation, e.message_id, e.draft, e.sender, r.message
                from emails e join runs r on r.id = e.run_id
                where e.mailbox = %s and e.sent_match is null and e.draft is not null
                  and e.filed_at > now() - interval '14 days'
                  and (e.checked_at is null or e.checked_at < now() - interval '15 minutes')
                order by e.checked_at nulls first limit 1 for update of e skip locked
                """,
                (self.mailbox.address,),
            )
            email = await cur.fetchone()
            if email is None:
                return False
            sent = await self.mailbox.sent_reply(email["conversation"], email["message_id"])
            likeness = None
            if sent is not None:
                sent = own_words(sent, email["sender"], texts_in(email["message"]))
                # As it looked in the mailbox, or its Markdown would count as edited away.
                draft, _ = for_email(email["draft"])
                likeness = match(draft, sent)
                if sent and likeness < 1:
                    key = f"learn:{email['id']}"
                    await learn_from(conn, self.person, draft, sent, key)
            await conn.execute(
                "update emails set checked_at = now(), sent_match = %s where id = %s",
                (likeness, email["id"]),
            )
            return True


def with_warning(sender: str, to: str, body: str) -> str:
    """The sender picks where a reply goes. Point it out if that is somewhere else altogether."""
    if sender.lower().rpartition("@")[2] == to.lower().rpartition("@")[2]:
        return body
    warning = f"[Check this before you send: it goes to {to}, but the email came from {sender}.]"
    return f"{warning}\n\n{body}"


def texts_in(message: str) -> str:
    """The email and the conversation before it, from what prompt() made of them."""
    try:
        content = json.loads(message.partition("\n")[2])
        return f"{content['body']}\n{content['earlier_in_conversation']}"
    except (ValueError, KeyError, TypeError):
        return ""


# Below this, the owner could well have written the same line, such as "Best regards".
WORDS_OF_A_QUOTE = 4


def own_words(sent: str, sender: str = "", original: str = "") -> str:
    """A sent reply without the earlier email that mail programs quote under it.

    Each program and language does that in its own way. So this also looks for the sender's address
    in a line above a quote, and for lines that were in the email that the reply answers.
    """
    sent = re.split(r"^On .{0,200}?wrote:\s*$", sent, maxsplit=1, flags=re.M | re.S)[0]
    known = " ".join(original.split())
    lines = sent.splitlines()
    kept = []
    for i, line in enumerate(lines):
        if _begins_quote(lines[i : i + 3], sender):
            break
        words = line.split()
        if line.startswith(">") or (len(words) >= WORDS_OF_A_QUOTE and " ".join(words) in known):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def _begins_quote(lines: list[str], sender: str) -> bool:
    first = lines[0].strip()
    if re.match(r"-{2,}\s?(Original Message|Forwarded message)\b", first, re.I):
        return True
    named = bool(sender) and sender.lower() in first.lower()
    if named and first.endswith(":"):
        return True
    # As Outlook does: "From: ...", "Sent: ..." and "To: ...", in the language of the owner.
    fields = [re.match(r"\W{0,3}(\w+)\W{0,3}:", line.strip()) for line in lines]
    known = fields[0] and fields[0][1].lower() in ("from", "von", "de", "da", "van", "från", "fra")
    return len(lines) == 3 and all(fields) and bool(known or named)


def match(draft: str, sent: str) -> float:
    """How alike a draft and the sent reply are, word by word, from 0 to 1."""
    return SequenceMatcher(None, draft.split(), sent.split(), autojunk=False).ratio()


async def report(queue: RunQueue, days: int) -> str:
    """The number that shows whether the drafts are any good."""
    async with queue.pool.connection() as conn:
        cur = await conn.execute(
            """
            select count(*) as emails,
                   count(filed_at) as drafts,
                   count(sent_match) as answered,
                   count(*) filter (where sent_match >= %s) as kept
            from emails where received_at > now() - make_interval(days => %s)
            """,
            (LITTLE_EDITING, days),
        )
        n = await cur.fetchone()
    share = f"{n['kept'] / n['drafts']:.0%}" if n["drafts"] else "no drafts yet"
    return (
        f"Last {days} days\n"
        f"Sent with little or no editing: {share}\n"
        f"  {n['emails']} emails, {n['drafts']} drafts, {n['answered']} answered, "
        f"{n['kept']} with little or no editing"
    )


def email_tools(queue: RunQueue) -> list[BaseTool]:
    async def record(run_id: UUID, draft: str | None, reason: str | None) -> str:
        async with queue.pool.connection() as conn:
            cur = await conn.execute(
                "update emails set draft = %s, skip_reason = %s "
                "where run_id = %s and filed_at is null",
                (draft, reason, run_id),
            )
        return "Saved." if cur.rowcount else "There is no email to answer here."

    @tool
    async def write_draft(body: str, runtime: ToolRuntime) -> str:
        """Save the reply to this email as a draft for the owner to review. Sends nothing.

        Args:
            body: The body of the reply. Write it as people write emails. Markdown for a list, a
                link or bold is shown as such, so use it only where it helps. The address and
                subject are added.
        """
        if not body.strip():
            return "Not saved: the draft is empty."
        return await record(current_run_id(runtime), clean(body).strip(), None)

    @tool
    async def skip_email(reason: str, runtime: ToolRuntime) -> str:
        """Leave this email without a draft, because it needs no reply.

        Args:
            reason: Why, in a few words.
        """
        return await record(current_run_id(runtime), None, clean(reason).strip() or "no reason")

    return [write_draft, skip_email]
