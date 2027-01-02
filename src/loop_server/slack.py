"""Slack: takes messages in, and posts answers and approval buttons back.

It connects out to Slack (Socket Mode), so it needs no public address.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import httpx2
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp
from slack_sdk.errors import SlackApiError
from slack_sdk.http_retry.builtin_async_handlers import AsyncRateLimitErrorRetryHandler
from slack_sdk.web.async_client import AsyncWebClient

from loop_server import email, leavers, pulls, received
from loop_server.asking import TOLD, can_be_asked
from loop_server.config import SlackSettings
from loop_server.connections import (
    NAME,
    Connection,
    Connections,
    Unreachable,
    make_connections,
)
from loop_server.conversations import Conversations
from loop_server.custom import (
    PREFIX,
    AgentRemoved,
    CustomAgent,
    CustomAgents,
    Refused,
    addressed,
)
from loop_server.db import (
    FROM_STRANGERS,
    STRANGERS_HOURS,
    IdempotencyConflict,
    NotPending,
    RunQueue,
    log_event,
)
from loop_server.formats import pieces
from loop_server.given import Given, contents, files_with
from loop_server.oauth import Failed
from loop_server.people import as_person
from loop_server.plan import PlanUsedUp
from loop_server.questions import about_what, details_of, question_for
from loop_server.signin import (
    GITHUB,
    GMAIL,
    LINK_MINUTES,
    MAIL,
    Code,
    SignInFailed,
    SignIns,
    make_sign_ins,
    not_installed,
)
from loop_server.slack_files import wanted
from loop_server.slack_threads import SlackThreads, Unread, text_of
from loop_server.suggestions import DAYS, SUGGESTED, Suggestion, decide, of_night
from loop_server.tuning import LIMITS, Tuning, amount, dollars
from loop_server.wording import show_hidden

log = logging.getLogger(__name__)

# Slack allows 12,000 characters in one markdown message and 3,000 in one block of text.
MESSAGE_CHARACTERS = 11_000
BLOCK_CHARACTERS = 2_900
MAX_ARGUMENT_BLOCKS = 10
FRESH = (
    "This is a new conversation. I keep my notes about you, and I can look up "
    "earlier conversations when you refer to them."
)
STILL_BUSY = 'I am still working on something here. Wait for it or say "stop", then ask again.'
STOPPED_ALL = "I stopped everything that was running in our direct messages."

# A person's message without an answer for this long gets a note, once.
SLOW_SECONDS = 60
WORKING = "This is taking a while. I am still working on it, and will answer here."
NOT_STARTED = "I have not started on this yet. It is waiting for its turn, and I will answer here."

UNKNOWN_QUESTION = "I no longer know this request. Please ask me again."

LIMIT_REACHED = "Today's spending limit is reached."
PLAN_USED_UP = "The Claude plan that I run on is used up for now."

# What an admin can send in these words alone.
TUNE = re.compile(
    r"(?:limits?(?: (?P<which>run|day|person|strangers) \$?(?P<dollars>\d{1,9}(?:\.\d{1,2})?)"
    r"|(?P<reset> reset))?|(?P<model>model reset))[ .!]*",
    re.I,
)

LEAVERS_SECONDS = 3600
CHANNELS_SECONDS = 300
MAX_NAMED = 10
NO_EMAIL = (
    "I know people by their email address, and Slack does not show me yours. Whoever set me up can "
    "add the permission users:read.email to the Slack app, and install it again."
)
DISCONNECTED = (
    "Your GitHub is disconnected, and I deleted the sign-in. To withdraw it at GitHub too, go to "
    "https://github.com/settings/apps/authorizations."
)

# When suggestions from the night are sent, in the person's own timezone.
MORNING = 8
BECAME = {
    "declined": "Declined. I will not suggest this again.",
    "expired": "No answer, so nothing changed.",
    "approved": "Approved. I am saving it now.",
    "saving": "Approved. I am saving it now.",
    "saved": "Approved and saved.",
    "failed": "Approved, but not saved.",
}

# Where links may lead in an answer by an agent that read what others wrote, besides GitHub.
LINK_SITES = """array(select links_to from connections
                   where links_to <> '*' and removed_at is null) as link_sites,
             array(select distinct unnest(f.found_links) from runs f where f.id in (
                       select o.id from runs o where o.thread_id = r.thread_id
                       union all select o.id from runs p join runs o on o.asked_by = p.id
                       where p.thread_id = r.thread_id)) as found_links"""

# Slack errors worth another try. Any other means the message can never be posted.
CAREFUL = "The agent read what others wrote, so open files with care."

PASSING_ERRORS = {
    "fatal_error",
    "internal_error",
    "ratelimited",
    "rate_limited",
    "request_timeout",
    "service_unavailable",
}


def make_client(token: str, base_url: str = AsyncWebClient.BASE_URL) -> AsyncWebClient:
    client = AsyncWebClient(token=token, base_url=base_url)
    client.retry_handlers.append(AsyncRateLimitErrorRetryHandler(max_retry_count=2))
    return client


async def run_slack(queue: RunQueue, settings: SlackSettings, stop: asyncio.Event) -> None:
    client = make_client(settings.slack_bot_token.get_secret_value())
    me = await client.auth_test()
    sign_ins = make_sign_ins(queue.pool, settings)
    await use_emails(queue, client)
    connections = make_connections(queue.pool, settings, sign_ins)
    app = make_app(
        queue, client, me["team_id"], sign_ins, settings.is_local, me["user_id"], connections
    )
    socket = AsyncSocketModeHandler(app, settings.slack_app_token.get_secret_value())
    await socket.connect_async()
    watching = [
        asyncio.create_task(forget_leavers(queue, Members(client, me["team_id"]))),
        asyncio.create_task(name_channels(queue, client)),
    ]
    try:
        await Delivery(
            queue,
            client,
            settings.ui_url,
        ).serve(stop, settings.poll_seconds)
    finally:
        for task in watching:
            task.cancel()
        await socket.close_async()


class Members:
    """Who may use the agent: full members of this workspace."""

    def __init__(self, client: AsyncWebClient, team_id: str) -> None:
        self.client = client
        self.team_id = team_id

    async def find(self, user_id: str) -> dict[str, Any] | None:
        """The person's profile, or None if they may not use the agent."""
        # Asked every time, so that someone who leaves loses access at once.
        user = await self.profile(user_id)
        return user if self.may_use(user) else None

    async def profile(self, user_id: str) -> dict[str, Any]:
        return (await self.client.users_info(user=user_id))["user"]

    def may_use(self, user: dict[str, Any]) -> bool:
        return user.get("team_id") == self.team_id and not any(
            user.get(flag)
            for flag in ("deleted", "is_bot", "is_restricted", "is_ultra_restricted", "is_stranger")
        )

    async def with_email(self, email: str) -> dict[str, Any] | None:
        """The member with this address, or None if there is none now."""
        user = await with_address(self.client, email)
        return await self.find(user["id"]) if user else None


async def with_address(client: AsyncWebClient, email: str) -> dict[str, Any] | None:
    try:
        return (await client.users_lookupByEmail(email=email))["user"]
    except SlackApiError as error:
        if error.response["error"] == "users_not_found":
            return None
        raise


def person_of(user: dict[str, Any]) -> str | None:
    """Who this is in every system. None if Slack does not tell, or has not confirmed it."""
    if user.get("is_email_confirmed") is False:
        return None
    return as_person(user.get("profile", {}).get("email") or "")


async def use_emails(queue: RunQueue, client: AsyncWebClient) -> None:
    """Replace the Slack user ids, by which people were known before, with their addresses."""
    places = [("notes", "owner"), ("runs", "requested_by"), ("schedules", "requested_by")]
    try:
        async with queue.pool.connection() as conn:
            query = " union ".join(
                f"select {column} as id from {table} where {column} ~ '^[UW][A-Z0-9]{{2,20}}$'"
                for table, column in places
            )
            for row in await (await conn.execute(query)).fetchall():
                try:
                    person = person_of((await client.users_info(user=row["id"]))["user"])
                except SlackApiError as error:
                    if error.response["error"] in PASSING_ERRORS:
                        raise
                    person = None
                if person is None:
                    log.warning("no email address for %s, so their notes stay unused", row["id"])
                    continue
                async with conn.transaction():
                    for table, column in places:
                        await conn.execute(
                            f"update {table} set {column} = %s where {column} = %s",
                            (person, row["id"]),
                        )
    except Exception:
        log.exception("could not replace the Slack user ids; trying again at the next start")


async def forget_leavers(queue: RunQueue, members: Members) -> None:
    """End what goes on for people who left, as schedules and agents run without them."""
    while True:
        try:
            for person in await leavers.people(queue.pool):
                if await members.with_email(person) is None:
                    await leavers.end_all(queue.pool, person)
                    log.info("ended everything of %s, who may no longer use this", person)
        except Exception:
            log.exception("could not check who left; trying again")
        await asyncio.sleep(LEAVERS_SECONDS)


async def name_channels(queue: RunQueue, client: AsyncWebClient) -> None:
    """Keep the names of the channels in which people talk to loop, for the web application."""
    while True:
        try:
            while await name_next_channel(queue, client):
                pass
        except Exception:
            log.exception("could not look up the names of channels; trying again")
        await asyncio.sleep(CHANNELS_SECONDS)


async def name_next_channel(queue: RunQueue, client: AsyncWebClient) -> bool:
    async with queue.pool.connection() as conn:
        cur = await conn.execute(
            "select distinct c.channel from slack_conversations c "
            "left join slack_channels n on n.channel = c.channel where c.channel not like 'D%' "
            "and (n.looked_at is null or n.looked_at < now() - interval '1 day') limit 1"
        )
        row = await cur.fetchone()
    if row is None:
        return False
    try:
        name = (await client.conversations_info(channel=row["channel"]))["channel"].get("name")
    except SlackApiError as error:
        if error.response["error"] in PASSING_ERRORS:
            raise
        # Most likely the app lacks channels:read. The channel can be chosen without its name.
        name = None
    async with queue.pool.connection() as conn:
        await conn.execute(
            "insert into slack_channels (channel, name) values (%s, %s) on conflict (channel) "
            "do update set name = excluded.name, looked_at = now()",
            (row["channel"], name),
        )
    return True


class Connecting:
    """Connects people's own accounts, without a model in between."""

    def __init__(
        self,
        client: AsyncWebClient,
        sign_ins: SignIns | None,
        is_local: bool = False,
        connections: Connections | None = None,
    ) -> None:
        self.connections = connections
        self.client = client
        self.is_local = is_local
        self.sign_ins = sign_ins
        self.waiting: dict[str, asyncio.Task] = {}

    async def handle(
        self, change: str, service: str, person: str, user_id: str, place: dict[str, str]
    ) -> None:
        if service in MAIL:
            await self._inbox(change, service, person, user_id, place)
            return
        if self.sign_ins is None or self.sign_ins.github is None:
            await self._say(place, "GitHub sign-in is not set up on this server yet.")
            return
        if change == "connect" and not await self.sign_ins.github_on():
            await self._say(place, not_installed(GITHUB, "GitHub"))
            return
        # A code asked for earlier must not connect anything after this.
        if earlier := self.waiting.pop(person, None):
            earlier.cancel()
        if change == "disconnect":
            had_one = await self.sign_ins.forget(person, GITHUB)
            await self._say(place, DISCONNECTED if had_one else "Your GitHub is not connected.")
            return
        code = await self.sign_ins.github.begin()
        # Others in a channel must not see the code: whoever types it in connects their account.
        private = place if place["channel"].startswith("D") else {"channel": user_id}
        await self._say(
            private,
            f"To connect your GitHub, open {code.url} and enter `{code.user_code}`. It works for "
            f"{code.expires_in / 60:.0f} minutes. Do not share it, and only enter a code that you "
            "asked for yourself.",
        )
        if private is not place:
            await self._say(place, "I sent you a direct message to connect your GitHub.")
        task = asyncio.create_task(self._finish(person, code, private))
        self.waiting[person] = task

    async def _inbox(
        self, change: str, service: str, person: str, user_id: str, place: dict[str, str]
    ) -> None:
        mail = MAIL[service]
        if change == "disconnect":
            if self.sign_ins:
                await self.sign_ins.drop_link(person, service)
            if self.sign_ins and await self.sign_ins.forget(person, service):
                text = (
                    f"Your {mail.title} is disconnected, and I deleted the sign-in. To withdraw it "
                    f"at {mail.company} too, go to {mail.withdraw}."
                )
            else:
                text = f"Your {mail.title} is not connected"
                # Without people's own sign-ins, Gmail's can be there.
                text += ", or only in the settings of the server." if service == GMAIL else "."
            await self._say(place, text)
            return
        if self.sign_ins is None or service not in self.sign_ins.mail:
            await self._say(place, f"{mail.title} sign-in is not set up on this server yet.")
            return
        try:
            link = await self.sign_ins.start_link(person, service)
        except SignInFailed as error:
            await self._say(place, str(error))
            return
        where = (
            " It only works in a browser on the computer that I run on." if self.is_local else ""
        )
        # Slack would show the address in full, and it is long.
        private = place if place["channel"].startswith("D") else {"channel": user_id}
        await self._say(
            private,
            f"To connect your {mail.title}, <{link}|sign in to {mail.company} as {person}> and "
            f"allow what it asks for. The link works once, for {LINK_MINUTES} minutes.{where} "
            "After that, new email can start an agent of yours, such as one that drafts replies. "
            "I never send an email.",
        )
        if private is not place:
            await self._say(place, f"I sent you a direct message to connect your {mail.title}.")

    async def handle_connection(
        self,
        change: str,
        connection: Connection,
        person: str,
        user_id: str,
        place: dict[str, str],
        is_admin: bool,
    ) -> None:
        """The same for a system that an admin connected."""
        name = connection.name
        if connection.sign_in == "none":
            await self._say(place, f"{name} needs no sign-in, so there is nothing to do.")
            return
        if self.sign_ins is None:
            await self._say(place, "Sign-ins are not set up on this server yet.")
            return
        if change == "disconnect":
            await self.sign_ins.drop_link(person, connection.service)
            had_one = await self.sign_ins.forget(person, connection.service)
            text = f"Your {name} is disconnected, and I deleted the sign-in. "
            text += "If you want it gone there too, withdraw it in your account."
            await self._say(place, text if had_one else f"Your {name} is not connected.")
            return
        private = place if place["channel"].startswith("D") else {"channel": user_id}
        use = "Agents use your account only when they work for you."
        if connection.sign_in == "key":
            text = f"To connect {name}, give me your key for it in this form. Never send it as a "
            text += f"message. {use}"
            await self._offer_form(private, text, "Enter your key", f"key:{connection.id}")
        else:
            try:
                link = await self.connections.start_link(connection, person)
            except (Failed, httpx2.HTTPError) as error:
                await self._say(place, f"I could not begin the sign-in for {name}. {error}")
                return
            if link:
                where = " It only works in a browser on the computer that I run on."
                await self._say(
                    private,
                    f"To connect {name}, <{link}|sign in there with your own account>. The link "
                    f"works once, for {LINK_MINUTES} minutes. Do not share it. "
                    f"{use}{where if self.is_local else ''}",
                )
            elif is_admin:
                await self._offer_form(
                    private,
                    f"{name} does not let me introduce myself, so you have to set up an app there "
                    f"by hand first. Give it this return address: {self.connections.redirect} "
                    "Then enter here what you got for it.",
                    "Enter the app's details",
                    f"app:{connection.id}",
                )
            else:
                text = f'An admin first has to set up {name}, by sending me "connect {name}".'
                await self._say(place, text)
                return
        if private is not place:
            await self._say(place, f"I sent you a direct message to connect {name}.")

    async def _offer_form(self, place: dict[str, str], text: str, label: str, value: str) -> None:
        button = {
            "type": "button",
            "action_id": "open_form",
            "value": value,
            "text": {"type": "plain_text", "text": label},
            "style": "primary",
        }
        blocks = [mrkdwn(text), {"type": "actions", "elements": [button]}]
        await self.client.chat_postMessage(**place, text=text, blocks=blocks, unfurl_links=False)

    async def save_form(
        self, connection: Connection, person: str, asked: str, values: dict[str, str]
    ) -> str:
        """Returns what to tell the person. Raises Failed or Unreachable."""
        if asked == "app":
            await self.connections.set_app(connection, values["id"], values.get("secret") or None)
            return f'Saved. Now everyone can connect: send me "connect {connection.name}".'
        await self.connections.save_key(connection, person, values["key"])
        return (
            f"Your {connection.name} is connected. Agents use your key only when they work for "
            f'you. To undo this, say "disconnect {connection.name}".'
        )

    async def _finish(self, person: str, code: Code, private: dict[str, str]) -> None:
        try:
            tokens = await self.sign_ins.github.wait(code)
            await self.sign_ins.github.check_owner(tokens["access_token"], person)
            account = await self.sign_ins.github.account(tokens["access_token"])
            await self.sign_ins.save(person, account, tokens)
            text = (
                f"Your GitHub account {account} is connected. Agents use it only when they work "
                'for you, and only to read. To undo this, say "disconnect github".'
            )
        except SignInFailed as error:
            text = str(error)
        except Exception:
            log.exception("could not finish a GitHub sign-in")
            text = 'Something went wrong with the sign-in. Say "connect github" to try again.'
        await self._say(private, text)

    async def _say(self, place: dict[str, str], text: str) -> None:
        await self.client.chat_postMessage(
            **place, text=text, unfurl_links=False, unfurl_media=False
        )


def make_app(
    queue: RunQueue,
    client: AsyncWebClient,
    team_id: str,
    sign_ins: SignIns | None = None,
    is_local: bool = False,
    my_id: str = "",
    connections: Connections | None = None,
) -> AsyncApp:
    app = AsyncApp(client=client, request_verification_enabled=False)
    members = Members(client, team_id)
    custom = CustomAgents(queue.pool)
    connections = connections or Connections(queue.pool, sign_ins)
    connecting = Connecting(client, sign_ins, is_local, connections)
    threads = SlackThreads(queue.pool, client)

    async def tune(asked: re.Match, person: str) -> str:
        """Without a model in between, as loop cannot be asked once a limit is reached."""
        tuning = Tuning(queue.pool)
        if asked["model"]:
            await tuning.set_model(None, None, person)
            return "I work with the model from the server's settings again."
        if asked["reset"]:
            await tuning.set_limits({name: None for name, _ in LIMITS.values()}, person)
        elif asked["which"]:
            try:
                changed = {LIMITS[asked["which"].lower()][0]: amount(asked["dollars"])}
            except Refused as error:
                return str(error)
            await tuning.set_limits(changed, person)
        now = await queue.limits()
        shown = [
            f"{word}: {dollars(now[name])} for {what}"
            for word, (name, what) in LIMITS.items()
            if name in now
        ]
        text = "\n".join(["Spending limits that admins set:", *(shown or ["none"])])
        return (
            f"{text}\nAll others are as in the server's settings. To change one, send me "
            "*limit day 20*, with run, day, person or strangers. *limits reset* undoes all."
        )

    async def receive(event: dict[str, Any]) -> None:
        channel, ts = event["channel"], event["ts"]
        # A message outside any thread begins one, in a DM as well.
        thread_ts = event.get("thread_ts") or ts
        place = {"channel": channel, "thread_ts": thread_ts}
        try:
            user = await members.find(event["user"])
            if user is None:
                await client.chat_postMessage(
                    **place, text="Sorry, only full members of this workspace can use me."
                )
                return
            person = person_of(user)
            if person is None:
                await client.chat_postMessage(**place, text=NO_EMAIL)
                return
            await leavers.is_back(queue.pool, person)
            text = await name_mentions(members, read_text(event))
            if not text:
                return
            own = "|".join((GITHUB, *MAIL))
            if asked := re.fullmatch(rf"(connect|disconnect) ({own})[ .!]*", text, re.I):
                change, service = asked[1].lower(), asked[2].lower()
                await connecting.handle(change, service, person, user["id"], place)
                return
            if (asked := re.fullmatch(rf"(connect|disconnect) ({NAME})[ .!]*", text, re.I)) and (
                connection := await connections.named(asked[2])
            ):
                is_admin = await custom.roles.of(person) == "admin"
                await connecting.handle_connection(
                    asked[1].lower(), connection, person, user["id"], place, is_admin
                )
                return
            if tuned := TUNE.fullmatch(text):
                if await custom.roles.of(person) == "admin":
                    await client.chat_postMessage(**place, text=await tune(tuned, person))
                    return
            chosen = "assistant"
            # "name: message" starts a conversation with an agent that someone made.
            if not event.get("thread_ts") and (parts := addressed(text)):
                if (found := await custom.named(parts[0])) and can_be_asked(found):
                    chosen, text = found.key, parts[1]
            is_stop = text.lower().strip(" .!") == "stop"
            if is_stop and channel.startswith("D") and not event.get("thread_ts"):
                # Nothing runs in a thread that only begins here, so it means the whole DM.
                stopped = await stop_channel(queue, channel)
                await client.chat_postMessage(
                    **place, text=STOPPED_ALL if stopped else "Nothing is running here."
                )
                return
            thread_id, agent = await conversation(queue, channel, thread_ts, chosen)
            if re.fullmatch(r"(start (a )?)?new (conversation|chat)[ .!]*", text, re.I):
                fresh = await Conversations(queue.pool).start_new(thread_id)
                if fresh:
                    await threads.mark_read(thread_id, ts)
                await client.chat_postMessage(**place, text=FRESH if fresh else STILL_BUSY)
                return
            if is_stop:
                if not await queue.stop_thread(thread_id):
                    await client.chat_postMessage(**place, text="Nothing is running here.")
                return
            if agent != "assistant" and event.get("thread_ts") and (parts := addressed(text)):
                # The assistant passes such a message on by itself. Another agent cannot, so the
                # one that is named takes over, without seeing what was said before.
                if (found := await custom.named(parts[0])) and can_be_asked(found):
                    if not await is_version_of(custom, agent, found):
                        if not await hand_to(queue, thread_id, found.key):
                            await client.chat_postMessage(**place, text=STILL_BUSY)
                            return
                        agent = found.key
                    text = parts[1]
            if name := await custom.paused_name(agent):
                # In a thread, even a request to resume it would go to the paused agent.
                text = (
                    f"{name} is paused. Its owner or an admin can ask me to resume it, in a new "
                    "message outside this thread."
                )
                await client.chat_postMessage(**place, text=text)
                return
            # In a DM, every message comes here by itself.
            in_thread = event.get("thread_ts") and not channel.startswith("D")
            unread = Unread()
            if in_thread:
                unread = await threads.unread(
                    thread_id, event, my_id, Authors(members, my_id).describe
                )
            request = f"{sender_line(user, person)}\n{text}"
            # Its own first, as there is not room for everything.
            files = await received.fetch_all(
                wanted(client, [*(event.get("files") or ()), *unread.files])
            )
            # Slack can deliver an event twice. The key makes the second one do nothing.
            run = await queue.enqueue(
                f"{request}\n\n{unread.text}" if unread.text else request,
                thread_id,
                message_key(channel, ts),
                person,
                agent,
                others_wrote=unread.by_others,
                also=lambda conn, run_id: received.save(conn, run_id, files),
            )
            if in_thread and unread.is_read:
                await threads.mark_read(thread_id, ts)
        except IdempotencyConflict:
            return
        except Exception:
            log.exception("could not take a Slack message")
            await client.chat_postMessage(
                **place, text="Something went wrong and I did not get that. Please send it again."
            )
            return
        await react(client, "add", channel, ts)
        # The answer can be out already, if it was quick or if Slack sent this event twice.
        if (await queue.get(run.id)).delivered_at:
            await react(client, "remove", channel, ts)

    @app.event("message")
    async def on_message(event: dict[str, Any]) -> None:
        # Edits, joins and bot posts are messages too. Only take what a person wrote in a DM.
        if (
            event.get("channel_type") == "im"
            and event.get("subtype") in (None, "file_share")
            and event.get("user")
            and not event.get("bot_id")
        ):
            await receive(event)

    @app.event("app_mention")
    async def on_mention(event: dict[str, Any]) -> None:
        if event.get("user") and not event.get("bot_id") and not event["channel"].startswith("D"):
            await receive(event)

    @app.action(re.compile("^(approve|decline)$"))
    async def on_decision(
        ack: Callable[..., Awaitable], body: dict[str, Any], action: dict[str, Any], respond
    ) -> None:
        await ack()
        user_id, choice, message = body["user"]["id"], action["action_id"], body["message"]
        run_id, action_id = (UUID(part) for part in action["value"].split(":"))

        async def note(result: str, by: str) -> None:
            """Every press leaves a trace, as otherwise nobody can tell a lost one from none."""
            log.info("%s pressed for action %s of run %s: %s", choice, action_id, run_id, result)
            about = {"action_id": str(action_id), "choice": choice, "result": result, "by": by}
            await queue.log(run_id, "button_pressed", **about)

        async def tell(text: str) -> None:
            await respond(
                text,
                response_type="ephemeral",
                replace_original=False,
                thread_ts=message.get("thread_ts"),
            )

        try:
            run = await queue.get(run_id)
            if run is None:
                log.warning("%s pressed for run %s, which is not here", choice, run_id)
                await tell(UNKNOWN_QUESTION)
                return
            user = await members.find(user_id)
            person = person_of(user) if user else None
            if person is None or run.requested_by != person:
                await note("not theirs to decide", person or user_id)
                await tell("Only the person who asked for this can decide.")
                return
            await note_pressed(queue, action_id, body)
            try:
                decided = await queue.decide(
                    run_id, action_id, choice == "approve", decided_by=person
                )
                result = "saved" if decided else "no such action"
            except NotPending:
                decided, result = True, "already answered"
        except Exception:
            log.exception("could not record a decision")
            await tell("That was not recorded. Please press the button again.")
            return
        # It is saved by now, so nothing below may say otherwise. Delivery shows it if this fails.
        try:
            await note(result, person)
            if decided:
                await show_answer(queue, client, action_id)
            else:
                await tell(UNKNOWN_QUESTION)
        except Exception:
            log.exception("could not show a decision yet")

    @app.action(re.compile("^suggestion_(approve|decline)$"))
    async def on_suggestion(
        ack: Callable[..., Awaitable], body: dict[str, Any], action: dict[str, Any], respond
    ) -> None:
        await ack()
        try:
            user = await members.find(body["user"]["id"])
            person = person_of(user) if user else None
            approve = action["action_id"] == "suggestion_approve"
            # Delivery then shows in the message what became of it.
            if await decide(queue.pool, UUID(action["value"]), person, approve):
                return
            text = "Only the person whom I asked can decide."
        except Exception:
            log.exception("could not record a decision")
            text = "That was not recorded. Please press the button again."
        await respond(text, response_type="ephemeral", replace_original=False)

    async def who_and_what(user_id: str, value: str) -> tuple[str, str, Connection] | None:
        """Who uses a form, what it asks for, and the connection. None if they may not."""
        asked, _, connection_id = value.partition(":")
        user = await members.find(user_id)
        person = person_of(user) if user else None
        connection = await connections.of_service(f"connection:{connection_id}")
        if person is None or connection is None:
            return None
        if asked == "app" and await custom.roles.of(person) != "admin":
            return None
        return person, asked, connection

    @app.action("open_form")
    async def on_open_form(
        ack: Callable[..., Awaitable], body: dict[str, Any], action: dict[str, Any], respond
    ) -> None:
        await ack()
        found = await who_and_what(body["user"]["id"], action["value"])
        if found is None:
            text = "This form is not for you, or the connection is gone."
            await respond(text, response_type="ephemeral", replace_original=False)
            return
        _, asked, connection = found
        await client.views_open(
            trigger_id=body["trigger_id"], view=form(asked, connection.name, action["value"])
        )

    @app.view("connection_form")
    async def on_form(
        ack: Callable[..., Awaitable], body: dict[str, Any], view: dict[str, Any]
    ) -> None:
        # Slack closes the form with this. What follows can take longer than Slack waits.
        await ack()
        user_id = body["user"]["id"]
        values = {
            name: (field["value"].get("value") or "").strip()
            for name, field in view["state"]["values"].items()
        }
        try:
            found = await who_and_what(user_id, view["private_metadata"])
            if found is None:
                text = "Nothing was saved, as this form is not for you or the connection is gone."
            else:
                person, asked, connection = found
                text = await connecting.save_form(connection, person, asked, values)
        except Unreachable:
            text = "That key does not work there, or the service did not answer. I did not save it."
        except Failed as error:
            text = f"Nothing was saved. {error}"
        except Exception as error:
            # Without its text, which could hold what was typed in.
            log.error("could not save a connection form: %s", type(error).__name__)
            text = "Something went wrong, and nothing was saved. Please try again."
        await client.chat_postMessage(channel=user_id, text=text)

    return app


FORMS = {
    "key": [("key", "Your key", False)],
    "app": [("id", "Client ID", False), ("secret", "Client secret, if it has one", True)],
}


def form(asked: str, name: str, value: str) -> dict[str, Any]:
    """A Slack form for what must not be in a message, as messages are kept and searched."""
    return {
        "type": "modal",
        "callback_id": "connection_form",
        "private_metadata": value,
        "title": {"type": "plain_text", "text": f"Connect {name}"[:24]},
        "submit": {"type": "plain_text", "text": "Save"},
        "blocks": [
            {
                "type": "input",
                "block_id": field,
                "optional": optional,
                "label": {"type": "plain_text", "text": label},
                "element": {"type": "plain_text_input", "action_id": "value"},
            }
            for field, label, optional in FORMS[asked]
        ],
    }


def read_text(event: dict[str, Any]) -> str:
    text = re.sub(r"^\s*<@[A-Z0-9]+>", "", event.get("text") or "")
    return text_of({"text": text, "files": event.get("files")})


async def name_mentions(members: Members, text: str) -> str:
    """Put names and addresses in place of mentions, whose ids mean nothing to the agent."""
    for user_id in list(dict.fromkeys(re.findall(r"<@([A-Z0-9]+)(?:\|[^>]*)?>", text)))[:MAX_NAMED]:
        try:
            user = await members.find(user_id)
        except SlackApiError:
            continue
        if user and (person := person_of(user)):
            text = re.sub(rf"<@{user_id}(?:\|[^>]*)?>", f"@{shown_name(user)} ({person})", text)
    return text


class Authors:
    """Says who wrote the messages of a thread. Looks each person up once."""

    def __init__(self, members: Members, my_id: str) -> None:
        self.members = members
        self.names = {my_id: "You"} if my_id else {}

    async def describe(self, message: dict[str, Any], text: str) -> tuple[str, str]:
        user_id = message.get("user") or message.get("bot_id") or ""
        if user_id not in self.names:
            self.names[user_id] = await self._name(message)
        return self.names[user_id], await name_mentions(self.members, text)

    async def _name(self, message: dict[str, Any]) -> str:
        if message.get("bot_id") or not message.get("user"):
            profile = message.get("bot_profile") or {}
            name = shown_name({"name": message.get("username") or profile.get("name")})
            return f"{name or 'Unknown'} (an app)"
        try:
            user = await self.members.profile(message["user"])
        except SlackApiError:
            return f"Unknown person {message['user']}"
        if not self.members.may_use(user):
            return f"{shown_name(user)} (not a full member of this workspace)"
        person = person_of(user)
        return f"{shown_name(user)} ({person})" if person else shown_name(user)


def shown_name(user: dict[str, Any]) -> str:
    # People choose their own names, so keep one from passing for more than a name.
    return re.sub(r"[^\w .'-]", "", user.get("real_name") or user.get("name") or "")[:60]


def sender_line(user: dict[str, Any], person: str) -> str:
    return f"From {shown_name(user)} ({person}, timezone {user.get('tz') or 'UTC'}):"


def message_key(channel: str, ts: str) -> str:
    """The idempotency key of the run for a Slack message. It also says which message that was."""
    return f"slack:{channel}:{ts}"


async def react(client: AsyncWebClient, change: str, channel: str, ts: str) -> None:
    """Add or remove the eyes that say a message is being worked on."""
    try:
        call = client.reactions_add if change == "add" else client.reactions_remove
        await call(channel=channel, timestamp=ts, name="eyes")
    except (SlackApiError, aiohttp.ClientError, TimeoutError):
        # Only a courtesy, and it fails if the reaction is there, or gone, already.
        log.debug("could not %s a reaction", change, exc_info=True)


async def stop_channel(queue: RunQueue, channel: str) -> int:
    """Stop everything unfinished in all conversations of a DM."""
    async with queue.pool.connection() as conn:
        cur = await conn.execute(
            "select distinct c.thread_id from slack_conversations c "
            "join runs r on r.thread_id = c.thread_id "
            "where c.channel = %s and r.finished_at is null",
            (channel,),
        )
        rows = await cur.fetchall()
    return sum([await queue.stop_thread(row["thread_id"]) for row in rows])


async def conversation(
    queue: RunQueue, channel: str, thread_ts: str, agent: str = "assistant"
) -> tuple[UUID, str]:
    """The thread and agent for a Slack conversation, made on first use."""
    find = "select thread_id, agent from slack_conversations where channel = %s and thread_ts = %s"
    async with queue.pool.connection() as conn:
        row = await (await conn.execute(find, (channel, thread_ts))).fetchone()
        if row is None:
            thread_id = uuid4()
            async with conn.transaction():
                await conn.execute("insert into threads (id) values (%s)", (thread_id,))
                cur = await conn.execute(
                    "insert into slack_conversations values (%s, %s, %s, %s) "
                    "on conflict do nothing",
                    (thread_id, channel, thread_ts, agent),
                )
                if cur.rowcount == 0:
                    await conn.execute("delete from threads where id = %s", (thread_id,))
            row = await (await conn.execute(find, (channel, thread_ts))).fetchone()
        return row["thread_id"], row["agent"]


async def is_version_of(agents: CustomAgents, key: str, agent: CustomAgent) -> bool:
    if not key.startswith(PREFIX):
        return False
    try:
        return (await agents.of_run(key)).id == agent.id
    except AgentRemoved:
        return False


async def hand_to(queue: RunQueue, thread_id: UUID, agent: str) -> bool:
    """Go on with another agent in a Slack thread, from nothing. Not while something runs."""
    if not await Conversations(queue.pool).start_new(thread_id):
        return False
    async with queue.pool.connection() as conn:
        await conn.execute(
            "update slack_conversations set agent = %s where thread_id = %s", (agent, thread_id)
        )
    return True


async def note_pressed(queue: RunQueue, action_id: UUID, body: dict[str, Any]) -> None:
    """Remember the message whose button was pressed, if it is not the one we know of.

    It is from before we kept that, was answered already, or was posted twice after a crash.
    """
    message = body["message"]
    if not any(block["type"] == "actions" for block in message["blocks"]):
        return
    pressed = question_in_slack(body["channel"]["id"], message["ts"], message["blocks"])
    async with queue.pool.connection() as conn:
        await conn.execute(
            "update actions set slack_message = %s "
            "where id = %s and slack_message->>'ts' is distinct from %s",
            (Jsonb(pressed), action_id, message["ts"]),
        )


def question_in_slack(channel: str, ts: str, blocks: list[dict[str, Any]]) -> dict[str, Any]:
    shown = [block for block in blocks if block["type"] != "actions"]
    return {"channel": channel, "ts": ts, "blocks": shown}


async def show_answer(queue: RunQueue, client: AsyncWebClient, action_id: UUID) -> None:
    """Put what became of a question in place of its buttons."""
    async with queue.pool.connection() as conn, conn.transaction():
        # One at a time, so that an older state cannot end up on top. Not a lock on the action, as
        # the worker would have to wait for Slack.
        await conn.execute(
            "select pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(action_id),)
        )
        cur = await conn.execute(
            "select a.run_id, a.status, a.decided_by, a.slack_message, (select count(*) "
            "from actions o where o.run_id = a.run_id and o.status = 'pending') as waiting "
            "from actions a where a.id = %s and a.slack_message is not null "
            "and a.status <> 'pending'",
            (action_id,),
        )
        row = await cur.fetchone()
        if row is None:
            return
        message, waiting, by = row["slack_message"], row["waiting"], None
        try:
            if row["decided_by"] and "@" in row["decided_by"]:
                by = await with_address(client, row["decided_by"])
        except SlackApiError:
            log.warning("could not look up who decided", exc_info=True)
        text = answer_text(row["status"], by and by["id"], waiting)
        try:
            await client.chat_update(
                channel=message["channel"],
                ts=message["ts"],
                text=text,
                blocks=[*message["blocks"], mrkdwn(text)],
            )
        except SlackApiError as error:
            reason = error.response["error"]
            if reason in PASSING_ERRORS:
                raise
            # For example, the message was deleted.
            log.error("Slack refused to update a question of run %s: %s", row["run_id"], reason)
            await log_event(conn, row["run_id"], "slack_refused", error=reason)
            waiting = 0
        # Forgotten once nothing in it can change, or else shown again when another is answered.
        left = Jsonb({**message, "waiting": waiting}) if waiting else None
        await conn.execute(
            "update actions set slack_message = %s where id = %s and slack_message = %s",
            (left, action_id, Jsonb(message)),
        )


def answer_text(status: str, user_id: str | None, waiting: int) -> str:
    if status == "cancelled":
        return "Stopped, so I did not do this."
    if status == "expired":
        text = "Nobody answered in time, so I did not do this."
    else:
        text = "Declined" if status == "rejected" else "Approved"
        text += f" by <@{user_id}>." if user_id else "."
    if waiting == 1:
        text += " One more request needs an answer before I continue."
    elif waiting:
        text += f" {waiting} more requests need an answer before I continue."
    return text


class Delivery:
    """Posts what the database says Slack has not been told yet.

    A crash between posting and noting it posts the message twice, which beats losing it.
    """

    def __init__(self, queue: RunQueue, client: AsyncWebClient, ui_url: str = "") -> None:
        self.queue = queue
        self.client = client
        self.ui_url = ui_url

    async def serve(self, stop: asyncio.Event, poll_seconds: float) -> None:
        while not stop.is_set():
            try:
                while (
                    await self.show_answered()
                    or await self.announce_action()
                    or await self.ask_in_private()
                    or await self.deliver_run()
                    or await self.post_scheduled()
                    or await self.post_pull_request()
                    or await self.tell_trouble()
                    or await self.tell_changed_tool()
                    or await self.ask_runner()
                    or await self.tell_offer()
                    or await self.send_suggestions()
                    or await self.show_decided()
                    or await self.tell_limit()
                    or await self.tell_slow()
                ):
                    pass
                pause = poll_seconds
            except Exception:
                log.exception("could not post to Slack; trying again")
                pause = 5
            try:
                async with asyncio.timeout(pause):
                    await stop.wait()
            except TimeoutError:
                pass

    async def show_answered(self) -> bool:
        """Show an answer that the message does not show yet, wherever it was given."""
        async with self.queue.pool.connection() as conn:
            cur = await conn.execute(
                """
                select a.id from actions a
                where a.slack_message is not null and a.status <> 'pending'
                  and a.slack_message->>'waiting' is distinct from (
                      select count(*)::text from actions o
                      where o.run_id = a.run_id and o.status = 'pending')
                order by a.decided_at limit 1
                """
            )
            row = await cur.fetchone()
        if row:
            await show_answer(self.queue, self.client, row["id"])
        return row is not None

    async def announce_action(self) -> bool:
        action = await self._post_next(
            """
            select a.id, a.run_id, a.tool, a.args, a.preview, r.requested_by, r.agent, c.channel,
                   c.thread_ts
            from actions a join runs r on r.id = a.run_id
                           left join runs asker on asker.id = r.asked_by
                           join slack_conversations c
                                on c.thread_id = coalesce(asker.thread_id, r.thread_id)
            where a.status = 'pending' and a.announced_at is null
            order by a.created_at limit 1 for update of a skip locked
            """,
            "update actions set announced_at = now() where id = %s",
            self._approval,
            self._keep_question,
        )
        return action is not None

    async def _keep_question(
        self, conn, row: dict[str, Any], channel: str, thread_ts: str | None
    ) -> None:
        """Remember where a question is, to show later what became of it."""
        message, sent = row["posted"]
        question = question_in_slack(sent["channel"], sent["ts"], message["blocks"])
        await conn.execute(
            "update actions set slack_message = %s where id = %s", (Jsonb(question), row["id"])
        )

    async def ask_in_private(self) -> bool:
        """Ask the person whose access it is, when an email or a pull request started the run."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"""
                select a.id, a.run_id, a.tool, a.args, a.preview, r.requested_by, r.agent,
                       g.name, e.sender, e.subject, p.repository, p.number, p.title
                from actions a join runs r on r.id = a.run_id
                               left join emails e on e.run_id = r.id
                               left join pull_requests p on p.run_id = r.id
                               left join custom_agent_versions v on r.agent = 'custom:' || v.id
                               left join custom_agents g on g.id = v.agent_id
                where a.status = 'pending' and a.announced_at is null and {FROM_STRANGERS}
                  and not exists (select 1 from slack_conversations c
                                  where c.thread_id = r.thread_id)
                order by a.created_at limit 1 for update of a skip locked
                """
            )
            row = await cur.fetchone()
            if row is None:
                return False
            # What it says about a note is only for them, as in any direct message.
            row["channel"] = "D"
            user, person = None, row["requested_by"]
            try:
                user = await with_address(self.client, person) if person else None
                if user:
                    details = f"{about_what(row)}\n\n{await details_of(self.queue.pool, row)}"
                    details += f"\n\nAfter {STRANGERS_HOURS} hours without an answer, I go on "
                    details += "without this."
                    for message in approval_messages({**row, "details": details}):
                        sent = await self.client.chat_postMessage(
                            channel=user["id"], **message, unfurl_links=False, unfurl_media=False
                        )
                        row["posted"] = message, sent
                        await self._keep_question(conn, row, sent["channel"], None)
            except SlackApiError as error:
                if error.response["error"] in PASSING_ERRORS:
                    raise
                log.error("Slack refused a question of run %s: %s", row["run_id"], error)
                user = None
            await conn.execute(
                "update actions set announced_at = now() where id = %s", (row["id"],)
            )
        if user is None:
            log.warning("nobody in Slack to ask for run %s", row["run_id"])
            await self.queue.expire(row["run_id"], row["id"])
        return True

    async def _approval(self, action: dict[str, Any]) -> list[dict[str, Any]]:
        person = action["requested_by"]
        try:
            user = await with_address(self.client, person) if person else None
        except SlackApiError:
            # The question matters more than mentioning the person in it.
            log.warning("could not look up who to ask", exc_info=True)
            user = None
        details = await details_of(self.queue.pool, action)
        return approval_messages({**action, "user_id": user and user["id"], "details": details})

    async def deliver_run(self) -> bool:
        run = await self._post_next(
            f"""
            select r.id, r.id as run_id, r.thread_id, r.agent, r.status, r.output, r.error,
                   r.outside_text, r.idempotency_key, c.channel, c.thread_ts, {LINK_SITES},
                   exists (select 1 from pull_requests p join runs f on f.id = p.run_id
                           where f.thread_id = r.thread_id) as about_pull_request
            from runs r join slack_conversations c on c.thread_id = r.thread_id
            where r.finished_at is not null and r.delivered_at is null and r.purpose is null
            order by r.finished_at limit 1 for update of r skip locked
            """,
            "update runs set delivered_at = now() where id = %s",
            self._answer,
            self._post_files,
        )
        # Only once the answer is noted as delivered, as receive() checks that after it reacts.
        key = (run and run["idempotency_key"]) or ""
        if key.startswith("slack:"):
            _, channel, ts = key.split(":")
            await react(self.client, "remove", channel, ts)
        return run is not None

    async def _answer(self, run: dict[str, Any]) -> list[dict[str, Any]]:
        return result_messages(run)

    async def post_scheduled(self) -> bool:
        """Post what an agent did by itself, as the start of a conversation with it."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"""
                select r.id as run_id, r.thread_id, r.agent, r.status, r.output, r.error, r.post_to,
                       r.outside_text, a.name, {LINK_SITES}
                from runs r join custom_agent_versions v on r.agent = 'custom:' || v.id
                            join custom_agents a on a.id = v.agent_id
                where r.post_to is not null and r.finished_at is not null
                  and r.delivered_at is null
                order by r.finished_at limit 1 for update of r skip locked
                """
            )
            row = await cur.fetchone()
            if row is None:
                return False
            first, *rest = result_messages(row)
            text = first.get("markdown_text") or first["text"]
            place = {"channel": row["post_to"], "unfurl_links": False, "unfurl_media": False}
            try:
                sent = await self.client.chat_postMessage(
                    **place, markdown_text=f"**{row['name']}**\n\n{text}"
                )
                for message in rest:
                    await self.client.chat_postMessage(**place, **message, thread_ts=sent["ts"])
            except SlackApiError as error:
                reason = error.response["error"]
                if reason in PASSING_ERRORS:
                    raise
                log.error("Slack refused the answer of run %s: %s", row["run_id"], reason)
                await log_event(conn, row["run_id"], "slack_refused", error=reason)
            else:
                await self._post_files(conn, row, sent["channel"], sent["ts"])
                await self._begin_conversation(conn, row, sent)
            await conn.execute(
                "update runs set delivered_at = now() where id = %s", (row["run_id"],)
            )
            return True

    async def _post_files(
        self, conn, run: dict[str, Any], channel: str, thread: str | None
    ) -> None:
        """What was handed over with the answer, or where to get it.

        The answer is posted by now, so nothing here may fail and have it posted again.
        """
        files = (await files_with(conn, [run["run_id"]])).get(run["run_id"])
        if not files:
            return
        place = {"thread_ts": thread} if thread else {}
        data = await contents(conn, files)
        uploads = [{"filename": one.short, "file": data[one.id]} for one in files]
        # Like a link in an answer, a file could send something on once it is opened.
        about = CAREFUL if reads_others(run) else None
        try:
            await self.client.files_upload_v2(
                file_uploads=uploads, channel=channel, initial_comment=about, **place
            )
            return
        except Exception as error:
            reason = error.response["error"] if isinstance(error, SlackApiError) else repr(error)
            # "missing_scope" until an admin of Slack lets the app write files. See the README.
            log.warning("could not upload the files of run %s: %s", run["run_id"], reason)
        try:
            await self.client.chat_postMessage(
                channel=channel,
                markdown_text=where_files_are(files, run, self.ui_url),
                unfurl_links=False,
                unfurl_media=False,
                **place,
            )
        except Exception:
            log.warning("could not tell where the files are", exc_info=True)

    async def _begin_conversation(self, conn, row: dict[str, Any], sent: Any) -> None:
        await conn.execute(
            "insert into slack_conversations values (%s, %s, %s, %s) on conflict do nothing",
            (row["thread_id"], sent["channel"], sent["ts"], row["agent"]),
        )

    async def post_pull_request(self) -> bool:
        """Post one summary, and let its Slack thread go on with the agent that wrote it."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                select p.id, p.repository, p.number, p.title, p.author, p.run_id,
                       r.thread_id, r.agent, r.status, r.output, r.error,
                       true as about_pull_request,
                       a.channel
                from pull_requests p join runs r on r.id = p.run_id
                                     join custom_agents a on a.id = p.agent_id
                where p.posted_at is null and p.post_after <= now() and r.finished_at is not null
                  and a.removed_at is null
                order by r.finished_at limit 1 for update of p skip locked
                """
            )
            row = await cur.fetchone()
            if row is None:
                return False
            title = pulls.heading(row["repository"], row["number"], row["title"], row["author"])
            place = {"channel": row["channel"], "unfurl_links": False, "unfurl_media": False}
            try:
                [summary] = result_messages(row)[:1]
                text = summary.get("markdown_text") or summary["text"]
                sent = await self.client.chat_postMessage(
                    **place, markdown_text=f"{title}\n\n{text}"
                )
            except SlackApiError as error:
                reason = error.response["error"]
                if reason in PASSING_ERRORS:
                    raise
                # Most likely nobody invited the app to the channel yet, so keep the summary.
                log.error("Slack refused a summary for channel %s: %s", row["channel"], reason)
                await log_event(conn, row["run_id"], "slack_refused", error=reason)
                await conn.execute(
                    "update pull_requests set post_after = now() + interval '5 minutes' "
                    "where id = %s",
                    (row["id"],),
                )
                return True
            await conn.execute(
                "update pull_requests set posted_at = now() where id = %s", (row["id"],)
            )
            # Otherwise deliver_run would post it again, as an answer in the new conversation.
            await conn.execute(
                "update runs set delivered_at = now() where id = %s", (row["run_id"],)
            )
            await self._post_files(conn, row, sent["channel"], sent["ts"])
            await self._begin_conversation(conn, row, sent)
            return True

    async def tell_trouble(self) -> bool:
        """Say once in its channel that an agent cannot do its job."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "select id, name, channel, trouble from custom_agents "
                "where not trouble_told and removed_at is null limit 1 for update skip locked"
            )
            row = await cur.fetchone()
            if row is None:
                return False
            text = f"**{row['name']}** is not working. {row['trouble']}"
            try:
                await self.client.chat_postMessage(channel=row["channel"], markdown_text=text)
            except SlackApiError as error:
                if error.response["error"] in PASSING_ERRORS:
                    raise
                log.error("Slack refused a message for channel %s: %s", row["channel"], error)
            await conn.execute(
                "update custom_agents set trouble_told = true where id = %s", (row["id"],)
            )
            return True

    async def tell_changed_tool(self) -> bool:
        """Tell the admins once that a service changed a tool, so that it is off now."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "select t.connection_id, t.name, c.name as connection from connection_tools t "
                "join connections c on c.id = t.connection_id where not t.changed_told "
                "and c.removed_at is null limit 1 for update of t skip locked"
            )
            row = await cur.fetchone()
            if row is None:
                return False
            text = show_hidden(
                f"{row['connection']} changed what it says about its tool {row['name'][:200]}, so "
                "agents cannot use it now. To see the difference and decide, ask me to switch it "
                "on again."
            )
            cur = await conn.execute("select person from roles where role = 'admin'")
            for admin in await cur.fetchall():
                try:
                    if user := await with_address(self.client, admin["person"]):
                        await self.client.chat_postMessage(
                            channel=user["id"], blocks=[plain(text)], text=text
                        )
                except SlackApiError as error:
                    if error.response["error"] in PASSING_ERRORS:
                        raise
                    log.error("Slack refused a message for an admin: %s", error)
            await conn.execute(
                "update connection_tools set changed_told = true "
                "where connection_id = %s and name = %s",
                (row["connection_id"], row["name"]),
            )
            return True

    async def ask_runner(self) -> bool:
        """Tell someone once that an agent is set to run as them. They decide by asking loop."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                select a.id, a.name, a.channel, v.saved_by, v.runs_as
                from custom_agents a join custom_agent_versions v on v.agent_id = a.id
                where not a.runner_asked and a.removed_at is null
                  and v.seq = (select max(seq) from custom_agent_versions where agent_id = a.id)
                  -- Not at each change while somebody still edits it.
                  and (v.visit is null or v.created_at < now() - interval '2 minutes')
                limit 1 for update of a skip locked
                """
            )
            row = await cur.fetchone()
            if row is None:
                return False
            is_dm = row["channel"].startswith("D")
            where = "their direct messages with me" if is_dm else f"<#{row['channel']}>"
            text = (
                f"{row['saved_by']} wants the agent {row['name']} to run by itself as you. It "
                f"would use your access and post its answers in {where}. It does not run unless "
                "you agree.\nTo see exactly what it does and decide, send me: "
                f"*Let {row['name']} run as me*"
            )
            try:
                user = await with_address(self.client, row["runs_as"])
                if user:
                    await self.client.chat_postMessage(channel=user["id"], text=text)
            except SlackApiError as error:
                if error.response["error"] in PASSING_ERRORS:
                    raise
                log.error("Slack refused a question about agent %s: %s", row["name"], error)
                user = None
            trouble = f"I could not reach {row['runs_as']} in Slack to ask if it may run as them."
            await conn.execute(
                "update custom_agents set runner_asked = true, trouble = %s, trouble_told = %s "
                "where id = %s",
                (None if user else trouble, user is not None, row["id"]),
            )
            return True

    async def tell_offer(self) -> bool:
        """Tell someone once that an admin suggests a change to the agent for their email."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "select o.id, o.offered_by, a.owner from agent_offers o "
                "join custom_agents a on a.id = o.agent_id where not o.told and o.ended_at is null "
                "and a.removed_at is null limit 1 for update of o skip locked"
            )
            row = await cur.fetchone()
            if row is None:
                return False
            asked = (
                f"{row['offered_by']} suggests a change to the agent that drafts your email. "
                "Nothing changes unless you agree.\nTo see exactly what it is and decide, send me: "
                "*Show me the change to my email agent*"
            )
            missed = f"I could not reach {row['owner']} in Slack to ask about their email agent."
            for person, text in ((row["owner"], asked), (row["offered_by"], missed)):
                try:
                    if user := await with_address(self.client, person):
                        await self.client.chat_postMessage(channel=user["id"], text=text)
                        break
                except SlackApiError as error:
                    if error.response["error"] in PASSING_ERRORS:
                        raise
                    log.error("Slack refused a message about an email agent: %s", error)
            await conn.execute("update agent_offers set told = true where id = %s", (row["id"],))
            return True

    async def send_suggestions(self) -> bool:
        """Send someone what was suggested last night, once it is morning where they are."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "select s.run_id, s.person from suggestions s join runs r on r.id = s.run_id "
                "where s.ts is null and s.status = 'waiting' and s.send_after <= now() "
                "and r.finished_at is not null order by s.send_after limit 1 "
                "for update of s skip locked"
            )
            row = await cur.fetchone()
            if row is None:
                return False
            night, sent = (row["run_id"],), None
            try:
                if user := await with_address(self.client, row["person"]):
                    if later := not_before_morning(datetime.now(UTC), user.get("tz")):
                        await conn.execute(
                            "update suggestions set send_after = %s where run_id = %s",
                            (later, *night),
                        )
                        return True
                    await self._link_suggestions(conn, row["run_id"])
                    message = suggestion_message(await of_night(conn, row["run_id"]))
                    sent = await self.client.chat_postMessage(
                        channel=user["id"], **message, unfurl_links=False, unfurl_media=False
                    )
            except SlackApiError as error:
                reason = error.response["error"]
                if reason in PASSING_ERRORS:
                    raise
                log.error("Slack refused the suggestions of run %s: %s", row["run_id"], reason)
                await log_event(conn, row["run_id"], "slack_refused", error=reason)
            if sent:
                await conn.execute(
                    "update suggestions set channel = %s, ts = %s where run_id = %s",
                    (sent["channel"], sent["ts"], *night),
                )
            else:
                log.warning("nobody in Slack for the suggestions of run %s", row["run_id"])
                await conn.execute(
                    "update suggestions set status = 'expired' where run_id = %s", night
                )
            return True

    async def _link_suggestions(self, conn, run_id: UUID) -> None:
        cur = await conn.execute(
            "select s.id, r.idempotency_key as key from suggestions s "
            "join runs r on r.id = s.source where s.run_id = %s",
            (run_id,),
        )
        for row in await cur.fetchall():
            _, channel, ts = row["key"].split(":")
            try:
                found = await self.client.chat_getPermalink(channel=channel, message_ts=ts)
            except SlackApiError as error:
                if error.response["error"] in PASSING_ERRORS:
                    raise
                continue  # The message was deleted. The rest is worth reading without it.
            await conn.execute(
                "update suggestions set link = %s where id = %s", (found["permalink"], row["id"])
            )

    async def show_decided(self) -> bool:
        """Bring the message with someone's suggestions up to date."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            # All of the message, so that a change meanwhile waits, and is shown the next time.
            cur = await conn.execute(
                "select run_id, channel, ts from suggestions where run_id = ("
                "select run_id from suggestions where not is_shown and ts is not null "
                "order by seq limit 1) order by seq for update"
            )
            row = await cur.fetchone()
            if row is None:
                return False
            try:
                await self.client.chat_update(
                    channel=row["channel"],
                    ts=row["ts"],
                    **suggestion_message(await of_night(conn, row["run_id"])),
                )
            except SlackApiError as error:
                if error.response["error"] in PASSING_ERRORS:
                    raise
                log.error("Slack refused to update suggestions: %s", error)
            await conn.execute(
                "update suggestions set is_shown = true where run_id = %s", (row["run_id"],)
            )
            return True

    async def tell_limit(self) -> bool:
        """Say once that something waits for a limit to start over."""
        async with self.queue.pool.connection() as conn:
            # For emails, one message to the owner of the inbox stands for all of them.
            cur = await conn.execute(
                """
                with limited as materialized (
                    select r.id, r.seq, r.thread_id, r.asked_by, r.available_at, r.agent,
                           r.is_email, r.requested_by, r.post_to, r.error,
                           bool_or(exists (
                               select 1 from run_events e
                               where e.run_id = r.id and e.kind = 'limit_told'
                                 and (e.detail->>'until')::timestamptz >= r.available_at
                           )) over (partition by case when r.is_email then r.requested_by
                                                      else r.id::text end) as is_told
                    from (select id, seq, thread_id, asked_by, available_at, agent, requested_by,
                                 post_to, error, agent = %(email)s or exists (
                                     select 1 from emails where run_id = runs.id) as is_email
                          from runs where finished_at is null and status = 'queued') r
                    where r.available_at > now()
                      and exists (select 1 from run_events e
                                  where e.run_id = r.id and e.kind = 'limit_reached'
                                    and (e.detail->>'until')::timestamptz = r.available_at)
                )
                select r.id, r.available_at, r.requested_by, r.post_to, r.error,
                       a.name, c.channel, c.thread_ts
                from limited r left join runs asker on asker.id = r.asked_by
                               left join slack_conversations c
                                   on c.thread_id = coalesce(asker.thread_id, r.thread_id)
                               left join custom_agent_versions v on r.agent = 'custom:' || v.id
                               left join custom_agents a on a.id = v.agent_id
                where not r.is_told
                  and (c.channel is not null or r.post_to is not null or r.is_email)
                order by r.seq limit 1
                """,
                {"email": email.AGENT},
            )
            row = await cur.fetchone()
        if row is None:
            return False
        try:
            await self._say_limit(row)
        except SlackApiError as error:
            if error.response["error"] in PASSING_ERRORS:
                raise
            log.error("Slack refused to say that run %s waits: %s", row["id"], error)
        # Not in a transaction with the message, as stopping the run would have to wait for Slack.
        await self.queue.log(row["id"], "limit_told", until=row["available_at"].isoformat())
        return True

    async def _say_limit(self, row: dict[str, Any]) -> None:
        # Slack shows each reader their own time.
        until = row["available_at"].astimezone(UTC)
        plain_time = f"on {until:%d %B at %H:%M} UTC"
        when = f"<!date^{int(until.timestamp())}^{{date_short_pretty}} at {{time}}|{plain_time}>"
        why = PLAN_USED_UP if row["error"].startswith(PlanUsedUp.__name__) else LIMIT_REACHED
        if row["channel"]:
            place = {"channel": row["channel"]}
            if row["thread_ts"]:
                place["thread_ts"] = row["thread_ts"]
            text = f"{why} I will go on with this {when}. To end it, {how_to_stop(row['channel'])}."
        elif row["post_to"]:
            place = {"channel": row["post_to"]}
            text = f"{why} The agent {row['name']} will go on {when}."
        else:
            user = await with_address(self.client, row["requested_by"])
            if user is None:
                log.warning("nobody in Slack to tell that the drafts of %s wait", row["id"])
                return
            place = {"channel": user["id"]}
            text = f"{why} I will write the drafts for new emails {when}."
        await self.client.chat_postMessage(**place, text=text)

    async def tell_slow(self) -> bool:
        """Say once that an answer takes long, to a person who waits for it."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            # The time that a question waited for a person does not count.
            cur = await conn.execute(
                """
                select r.id, c.channel, c.thread_ts,
                       exists (select 1 from run_events e
                               where e.run_id = r.id and e.kind = 'started') as started
                from runs r join slack_conversations c on c.thread_id = r.thread_id
                where r.finished_at is null and not r.stop_requested and r.available_at <= now()
                  and (r.status <> 'waiting' or not exists (
                      select 1 from actions a join runs o on o.id = a.run_id
                      where r.id in (o.id, o.asked_by) and a.status = 'pending'))
                  and r.purpose is null and r.idempotency_key like 'slack:%%'
                  and greatest(r.created_at, (select max(a.decided_at)
                                              from actions a join runs o on o.id = a.run_id
                                              where r.id in (o.id, o.asked_by)))
                      < now() - make_interval(secs => %s)
                  and not exists (select 1 from run_events e
                                  where e.run_id = r.id and e.kind = 'slow_told')
                  -- About this, or what an agent was asked for it, a limit was or will be told.
                  and not exists (select 1 from run_events e join runs o on o.id = e.run_id
                                  where r.id in (o.id, o.asked_by) and (e.kind = 'limit_told'
                                    or e.kind = 'limit_reached'
                                       and (e.detail->>'until')::timestamptz > now()))
                order by r.created_at limit 1
                """,
                (SLOW_SECONDS,),
            )
            row = await cur.fetchone()
            if row is None:
                return False
            # Noted before it is posted: missing one matters less than repeating it. And the row is
            # not locked meanwhile, as the worker needs it.
            await log_event(conn, row["id"], "slow_told")
        place = {"channel": row["channel"]}
        if row["thread_ts"]:
            place["thread_ts"] = row["thread_ts"]
        text = f"{WORKING if row['started'] else NOT_STARTED} To end it, "
        text += f"{how_to_stop(row['channel'])}."
        try:
            await self.client.chat_postMessage(**place, text=text)
        except (SlackApiError, aiohttp.ClientError, TimeoutError):
            log.warning("could not say that run %s takes long", row["id"], exc_info=True)
        return True

    async def _post_next(
        self,
        find: str,
        mark: str,
        compose: Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]],
        then: Callable[..., Awaitable[None]] | None = None,
    ) -> dict[str, Any] | None:
        """Post what is next, and return it. After it is posted comes "then"."""
        async with self.queue.pool.connection() as conn, conn.transaction():
            row = await (await conn.cursor(row_factory=dict_row).execute(find)).fetchone()
            if row is None:
                return None
            place = {"channel": row["channel"]}
            # Empty for a DM from when all of it was one conversation, which can have schedules.
            if row["thread_ts"]:
                place["thread_ts"] = row["thread_ts"]
            try:
                for message in await compose(row):
                    # Fetching a preview would tell the linked site about the message.
                    sent = await self.client.chat_postMessage(
                        **place, **message, unfurl_links=False, unfurl_media=False
                    )
                    row["posted"] = message, sent
            except SlackApiError as error:
                if error.response["error"] in PASSING_ERRORS:
                    raise
                # For example, the channel was archived. Retrying would block all the others.
                log.error("Slack refused a message for run %s: %s", row["run_id"], error)
                reason = error.response["error"]
                # On this connection, because another one would wait for the row locked here.
                await log_event(conn, row["run_id"], "slack_refused", error=reason)
            else:
                if then:
                    await then(conn, row, row["channel"], row["thread_ts"])
            await conn.execute(mark, (row["id"],))
            return row


def how_to_stop(channel: str) -> str:
    in_dm = channel.startswith("D")
    return 'say "stop" in this thread' if in_dm else 'mention me with "stop" in this thread'


def reads_others(run: Mapping[str, Any]) -> bool:
    return bool(run.get("outside_text") or run.get("about_pull_request"))


def where_files_are(files: Sequence[Given], run: Mapping[str, Any], ui_url: str) -> str:
    # Names come from the agent, so they are shown as they are and not as formatting.
    names = ", ".join(f"`{one.short.replace('`', '')}`" for one in files)
    place = "loop's web application"
    if ui_url:
        place = f"[{place}]({ui_url}/conversations/{run['thread_id']}?run={run['run_id']})"
    careful = f" {CAREFUL}" if reads_others(run) else ""
    return f"Files to download in {place}: {names}.{careful}"


def result_messages(run: dict[str, Any]) -> list[dict[str, Any]]:
    if run["status"] == "stopped":
        return [{"text": "Stopped."}]
    if run["status"] == "failed":
        error = run["error"] or ""
        # Other errors can hold internal details, which belong in the log and not in a channel.
        kind, _, text = error.partition(": ")
        reason = text if kind in TOLD else ""
        reason = reason or f"The log of run {run['run_id']} has the details."
        return [{"text": f"I could not finish this. {reason}"}]
    # "<!" starts a mention of a whole channel. The invisible space turns it into plain text.
    text = (run["output"] or "Done.").replace("<!", "<\u200b!")
    if run["agent"] == pulls.AGENT or run.get("about_pull_request"):
        text = pulls.without_links(text)
    elif run.get("outside_text"):
        text = pulls.only_safe_links(
            text, run.get("link_sites") or (), run.get("found_links") or ()
        )
    return [{"markdown_text": piece} for piece in pieces(text, MESSAGE_CHARACTERS)]


def approval_messages(action: dict[str, Any]) -> list[dict[str, Any]]:
    text = show_hidden(action["details"])
    parts = [text[i : i + BLOCK_CHARACTERS] for i in range(0, len(text), BLOCK_CHARACTERS)]
    question = question_for(action["tool"])
    if action.get("user_id"):
        question = f"<@{action['user_id']}>, {question}"
    else:
        question = question[0].upper() + question[1:]
    blocks = [mrkdwn(question)]
    if len(parts) > MAX_ARGUMENT_BLOCKS:
        # Nobody should approve what they cannot read in full.
        blocks.append(plain("Too long to show here, so it can only be approved in the API."))
        parts, choices = [], ["decline"]
    else:
        choices = ["approve", "decline"]
    # Plain text, so that nothing in the details can format or hide itself.
    blocks += [plain(part) for part in parts]
    value = f"{action['run_id']}:{action['id']}"
    buttons = [
        {
            "type": "button",
            "action_id": choice,
            "value": value,
            "text": {"type": "plain_text", "text": choice.capitalize()},
            "style": "primary" if choice == "approve" else "danger",
        }
        for choice in choices
    ]
    return [{"text": question, "blocks": [*blocks, {"type": "actions", "elements": buttons}]}]


def not_before_morning(now: datetime, timezone: str | None) -> datetime | None:
    """When it is morning for this person, if that is still to come today."""
    try:
        here = now.astimezone(ZoneInfo(timezone or "UTC"))
    except (ZoneInfoNotFoundError, ValueError):
        here = now
    morning = here.replace(hour=MORNING, minute=0, second=0, microsecond=0)
    return morning if here < morning else None


def suggestion_message(suggestions: list[Suggestion]) -> dict[str, Any]:
    """All suggestions of a night, each with its buttons or with what became of it."""
    count = len(suggestions)
    # Those from what others ran into never mix with a person's own.
    of_team = bool(suggestions) and suggestions[0].source is None
    looked = (
        "I looked at what people on the team ran into with me and the agents, and have"
        if of_team
        else "I went through our latest conversations and have"
    )
    text = (
        f"{looked} {count} "
        f"{'suggestion' if count == 1 else 'suggestions'} for how I could do better. Nothing "
        f"changes unless you approve it. After {DAYS} days without an answer, I drop them."
    )
    blocks: list[dict[str, Any]] = [mrkdwn(text)]
    for number, one in enumerate(suggestions, 1):
        heading = SUGGESTED[one.kind].format(name=one.target)
        shown = show_hidden(one.shown)
        blocks += [{"type": "divider"}, mrkdwn(f"*{number}. {heading}*")]
        # Plain text, so that nothing in it can format or hide itself.
        blocks += [
            plain(shown[i : i + BLOCK_CHARACTERS]) for i in range(0, len(shown), BLOCK_CHARACTERS)
        ]
        blocks.append(plain(f"Why: {show_hidden(one.why)}"))
        if one.link:
            blocks.append(mrkdwn(f"<{one.link}|See the conversation>"))
        if one.status == "waiting":
            buttons = [
                {
                    "type": "button",
                    "action_id": f"suggestion_{choice}",
                    "value": str(one.id),
                    "text": {"type": "plain_text", "text": choice.capitalize()},
                    "style": style,
                }
                for choice, style in (("approve", "primary"), ("decline", "danger"))
            ]
            blocks.append({"type": "actions", "elements": buttons})
        else:
            became = " ".join(filter(None, (BECAME[one.status], one.result)))
            blocks.append(plain(show_hidden(became)))
    return {"text": text, "blocks": blocks}


def mrkdwn(text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def plain(text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "plain_text", "text": text, "emoji": False}}
