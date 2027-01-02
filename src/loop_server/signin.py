"""People's own accounts: signing in, and keeping the sign-ins encrypted.

GitHub signs people in with a short code. For an inbox, people open a link and come back to a page
of this server (see connect.py), as Google does not offer a code for Gmail.
"""

import asyncio
import hashlib
import json
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import aiohttp
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from loop_server.config import Settings
from loop_server.google import GoogleSignIn
from loop_server.microsoft import MicrosoftSignIn
from loop_server.people import as_person

GITHUB, GMAIL, OUTLOOK = "github", "gmail", "outlook"
# Of an agent that new email starts.
NO_INBOX = 'No inbox is connected. Sending me "connect gmail" or "connect outlook" fixes it.'
LINK_MINUTES = 10
# Get a new token this long before the old one ends.
EARLY_SECONDS = 300

Renew = Callable[[str], Awaitable[dict[str, Any] | None]]


@dataclass(frozen=True)
class MailService:
    """Where people can have an inbox that starts an agent of theirs."""

    key: str
    title: str
    # Whom they sign in to, and where they can withdraw that.
    company: str
    withdraw: str

    @property
    def path(self) -> str:
        """Where the company sends people back to, on this server."""
        return f"/connect/{self.key}"


MAIL = {
    one.key: one
    for one in (
        MailService(GMAIL, "Gmail", "Google", "https://myaccount.google.com/connections"),
        MailService(
            OUTLOOK,
            "Outlook",
            "Microsoft",
            "https://myapps.microsoft.com, or for a personal account to "
            "https://account.live.com/consent/Manage",
        ),
    )
}


def not_installed(key: str, title: str) -> str:
    return (
        f"{title} is a plugin, and it is not installed here yet. An admin can ask me to "
        f'"install the {key} plugin".'
    )


class SignInFailed(Exception):
    """The message is meant for the person."""


class NotConnected(Exception):
    """There is no working sign-in. The message is meant for the agent."""


@dataclass(frozen=True)
class Code:
    """What a person types in at GitHub, and what we ask GitHub about meanwhile."""

    user_code: str
    url: str
    device_code: str
    expires_in: float
    interval: float


class GitHubSignIn:
    def __init__(
        self,
        client_id: str,
        site: str = "https://github.com",
        api: str = "https://api.github.com",
        check_email: bool = False,
    ) -> None:
        self.client_id = client_id
        self.site = site
        self.api = api
        self.check_email = check_email

    async def begin(self) -> Code:
        # The scope asks for a token that ends after some hours, and one to renew it with.
        found = await self._post("login/device/code", scope="offline_access")
        if "device_code" not in found:
            raise RuntimeError(f"GitHub gave no code: {found.get('error')}")
        return Code(
            found["user_code"],
            found["verification_uri"],
            found["device_code"],
            float(found["expires_in"]),
            float(found["interval"]),
        )

    async def wait(self, code: Code) -> dict[str, Any]:
        """The tokens, once the person has typed in the code."""
        interval, ends = code.interval, time.monotonic() + code.expires_in
        while time.monotonic() < ends:
            await asyncio.sleep(interval)
            try:
                found = await self._token(
                    grant_type="urn:ietf:params:oauth:grant-type:device_code",
                    device_code=code.device_code,
                )
            except (aiohttp.ClientError, TimeoutError):
                continue
            error = found.get("error")
            if error is None:
                return found
            if error == "slow_down":
                interval = float(found.get("interval", interval + 5))
            elif error == "access_denied":
                raise SignInFailed("You cancelled the sign-in on GitHub, so nothing changed.")
            elif error == "expired_token":
                break
            elif error != "authorization_pending":
                raise RuntimeError(f"GitHub refused the sign-in: {error}")
        raise SignInFailed('The code has run out. Say "connect github" to get a new one.')

    async def renew(self, refresh_token: str) -> dict[str, Any] | None:
        """New tokens, or None if the sign-in has ended."""
        found = await self._token(grant_type="refresh_token", refresh_token=refresh_token)
        if found.get("error") == "bad_refresh_token":
            return None
        if "access_token" not in found:
            raise RuntimeError(f"GitHub did not renew a sign-in: {found.get('error')}")
        return found

    async def account(self, token: str) -> str:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        async with _session() as session, session.get(f"{self.api}/user", headers=headers) as reply:
            reply.raise_for_status()
            return (await reply.json())["login"]

    async def check_owner(self, token: str, person: str) -> None:
        """Else someone could have another person enter their code, and use that person's access."""
        if not self.check_email:
            return
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        url = f"{self.api}/user/emails?per_page=100"
        async with _session() as session, session.get(url, headers=headers) as reply:
            if reply.status in (403, 404):
                raise SignInFailed(
                    "GitHub does not let me see the email addresses of that account, so nothing "
                    'was connected. The GitHub App needs the permission "Email addresses".'
                )
            reply.raise_for_status()
            found = await reply.json()
        if person not in {as_person(item["email"]) for item in found if item["verified"]}:
            raise SignInFailed(
                f"That GitHub account does not have the confirmed address {person}, so nothing was "
                "connected. If it is yours, add the address at https://github.com/settings/emails."
            )

    async def _token(self, **values: str) -> dict[str, Any]:
        found = await self._post("login/oauth/access_token", **values)
        # As a moment in time, because it is read much later.
        if "expires_in" in found and "access_token" in found:
            found["ends_at"] = time.time() + float(found["expires_in"])
        return found

    async def _post(self, path: str, **values: str) -> dict[str, Any]:
        data = {"client_id": self.client_id, **values}
        async with (
            _session() as session,
            session.post(
                f"{self.site}/{path}", data=data, headers={"Accept": "application/json"}
            ) as reply,
        ):
            reply.raise_for_status()
            return await reply.json()


class SignIns:
    """The sign-ins in the database."""

    def __init__(
        self,
        pool: AsyncConnectionPool,
        key: str,
        github: GitHubSignIn | None,
        gmail: GoogleSignIn | None = None,
        outlook: MicrosoftSignIn | None = None,
    ) -> None:
        self.pool = pool
        # None if this server has no app at Google or Microsoft.
        self.gmail = gmail
        self.outlook = outlook
        # None if this server has no GitHub App.
        self.github = github
        # The first key encrypts. The others only read what was encrypted before a change of key.
        self.box = MultiFernet([Fernet(part.strip()) for part in key.split(",")])

    async def save(
        self, person: str, account: str, tokens: dict[str, Any], service: str = GITHUB
    ) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "insert into sign_ins (person, service, account, secret) values (%s, %s, %s, %s) "
                "on conflict (person, service) do update set account = excluded.account, "
                "secret = excluded.secret, connected_at = now()",
                (person, service, account, self.seal(person, service, tokens)),
            )

    async def forget(self, person: str, service: str | None = None) -> bool:
        """Delete one sign-in, or all of this person's."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "delete from sign_ins where person = %s and service = coalesce(%s, service)",
                (person, service),
            )
            if cur.rowcount and (service is None or service in MAIL):
                await _tell_agent(conn, person)
            return cur.rowcount > 0

    @property
    def mail(self) -> dict[str, GoogleSignIn | MicrosoftSignIn]:
        """Of the mail services, those that are set up on this server."""
        found = {GMAIL: self.gmail, OUTLOOK: self.outlook}
        return {key: one for key, one in found.items() if one}

    async def mail_on(self) -> set[str]:
        """The mail services that people can connect, as an admin installed their plugin."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select mail from plugins where removed_at is null and mail is not null"
            )
            return {row["mail"] for row in await cur.fetchall()}

    async def github_on(self) -> bool:
        """Whether people can connect GitHub, as an admin installed its plugin."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select 1 from connections where sign_in = 'github' and removed_at is null"
            )
            return await cur.fetchone() is not None

    async def end_mail(self, service: str) -> None:
        """Delete everyone's sign-ins at a mail service."""
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("delete from sign_in_links where service = %s", (service,))
            cur = await conn.execute(
                "delete from sign_ins where service = %s returning person", (service,)
            )
            for row in await cur.fetchall():
                await _tell_agent(conn, row["person"])

    async def start_link(self, person: str, service: str = GMAIL) -> str:
        """The address where this person can connect their inbox. Raises SignInFailed."""
        if service not in await self.mail_on():
            raise SignInFailed(not_installed(service, MAIL[service].title))
        for other in MAIL.values():
            # One agent works with one inbox, and both would have the same address.
            if other.key != service and person in await self.connected(other.key):
                raise SignInFailed(
                    f"Your {other.title} is connected, and you can have one inbox. Say "
                    f'"disconnect {other.key}" first.'
                )
        return self.mail[service].link(*await self.begin_link(person, service))

    async def connected(self, service: str) -> dict[str, datetime]:
        """Who has a sign-in there, and since when."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select person, connected_at from sign_ins where service = %s", (service,)
            )
            return {row["person"]: row["connected_at"] for row in await cur.fetchall()}

    async def begin_link(self, person: str, service: str) -> tuple[str, str]:
        """What a link has to hold: whose it is, as a secret, and what proves who began it."""
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        async with self.pool.connection() as conn:
            await conn.execute(
                "insert into sign_in_links values "
                "(%s, %s, %s, %s, now() + make_interval(mins => %s)) "
                "on conflict (person, service) do update set state_hash = excluded.state_hash, "
                "secret = excluded.secret, expires_at = excluded.expires_at",
                (person, service, _hash(state), self.box.encrypt(verifier.encode()), LINK_MINUTES),
            )
        return state, verifier

    async def whose_link(self, state: str) -> tuple[str, str] | None:
        """The person and the service of a link that works. It goes on working."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select person, service from sign_in_links "
                "where state_hash = %s and expires_at > now()",
                (_hash(state),),
            )
            row = await cur.fetchone()
        return (row["person"], row["service"]) if row else None

    async def take_link(self, state: str, service: str) -> tuple[str, str] | None:
        """Whose link this is, and its verifier. Only once, and only while it works."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "delete from sign_in_links where state_hash = %s and service = %s "
                "returning person, secret, expires_at > now() as works",
                (_hash(state), service),
            )
            row = await cur.fetchone()
        if row is None or not row["works"]:
            return None
        try:
            return row["person"], self.box.decrypt(bytes(row["secret"])).decode()
        except InvalidToken:
            return None

    async def drop_link(self, person: str, service: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "delete from sign_in_links where person = %s and service = %s", (person, service)
            )

    async def people(self) -> list[str]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("select distinct person from sign_ins")
            return [row["person"] for row in await cur.fetchall()]

    async def inboxes(self) -> dict[str, str]:
        """The Gmail refresh token of each person who connected an inbox."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select person, secret from sign_ins where service = %s", (GMAIL,)
            )
            rows = await cur.fetchall()
        opened = {row["person"]: self.unseal(row["person"], GMAIL, row["secret"]) for row in rows}
        return {person: tokens["refresh_token"] for person, tokens in opened.items() if tokens}

    async def token(
        self, person: str, service: str = GITHUB, name: str = "GitHub", renew: Renew | None = None
    ) -> str:
        """A token that works now. Raises NotConnected if there is none.

        name: what people call the service.
        renew: gets new tokens for a refresh token, or None if the sign-in has ended.
        """
        renew = renew or (self.github and self.github.renew)
        ended = False
        async with self.pool.connection() as conn, conn.transaction():
            # Locked, because a service can take each refresh token only once.
            cur = await conn.execute(
                "select secret from sign_ins where person = %s and service = %s for update",
                (person, service),
            )
            row = await cur.fetchone()
            tokens = self.unseal(person, service, row["secret"]) if row else None
            if tokens and tokens.get("ends_at", float("inf")) < time.time() + EARLY_SECONDS:
                if "refresh_token" in tokens:
                    tokens = await renew(tokens["refresh_token"])
                elif tokens["ends_at"] < time.time():
                    tokens = None
                if tokens:
                    await conn.execute(
                        "update sign_ins set secret = %s where person = %s and service = %s",
                        (self.seal(person, service, tokens), person, service),
                    )
                else:
                    ended = True
                    await conn.execute(
                        "delete from sign_ins where person = %s and service = %s",
                        (person, service),
                    )
                    if service in MAIL:
                        await _tell_agent(conn, person)
        if tokens is None:
            what = f"Their {name} sign-in has ended" if ended else f"They have not connected {name}"
            say = f"connect {name.lower()}"
            raise NotConnected(f'{what}. They can do it by sending this message: "{say}".')
        return tokens["access_token"]

    def lock(self, text: str) -> bytes:
        return self.box.encrypt(text.encode())

    def unlock(self, secret: bytes) -> str | None:
        try:
            return self.box.decrypt(bytes(secret)).decode()
        except InvalidToken:
            # Encrypted with a key that is no longer in the settings.
            return None

    def seal(self, person: str, service: str, tokens: dict[str, Any]) -> bytes:
        kept = {
            name: tokens[name]
            for name in ("access_token", "refresh_token", "ends_at")
            if name in tokens
        }
        # With whose it is inside, so that a row moved to another person does not work for them.
        return self.box.encrypt(json.dumps([person, service, kept]).encode())

    def unseal(self, person: str, service: str, secret: bytes) -> dict[str, Any] | None:
        try:
            *whose, tokens = json.loads(self.box.decrypt(bytes(secret)))
        except InvalidToken:
            # Encrypted with a key that is no longer in the settings.
            return None
        return tokens if whose == [person, service] else None


async def _tell_agent(conn: AsyncConnection, person: str) -> None:
    """Without the inbox, nothing starts the agent for it. EmailWatcher takes this back."""
    await conn.execute(
        "update custom_agents a set trouble = %s, trouble_told = true where a.owner = %s "
        "and a.removed_at is null and (select v.watches_inbox from custom_agent_versions v "
        "where v.agent_id = a.id order by v.seq desc limit 1)",
        (NO_INBOX, person),
    )


def make_sign_ins(pool: AsyncConnectionPool, settings: Settings) -> SignIns | None:
    """None if this server has no key to encrypt sign-ins with."""
    key = settings.encryption_key.get_secret_value()
    if not key:
        return None
    client_id = settings.github_client_id
    github = GitHubSignIn(client_id, check_email=settings.github_check_email) if client_id else None
    has_google = settings.gmail_client_id and settings.gmail_client_secret
    google = GoogleSignIn(settings, settings.public_url + MAIL[GMAIL].path) if has_google else None
    back = settings.public_url + MAIL[OUTLOOK].path
    microsoft = MicrosoftSignIn(settings, back) if settings.has_outlook else None
    return SignIns(pool, key, github, google, microsoft)


def _hash(state: str) -> bytes:
    return hashlib.sha256(state.encode()).digest()


def _session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=20))
