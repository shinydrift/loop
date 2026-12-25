"""People's own accounts: signing in, and keeping the sign-ins encrypted.

GitHub signs people in with a short code, so this server needs no public address.
"""

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any

import aiohttp
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from psycopg_pool import AsyncConnectionPool

from loop_server.config import Settings

GITHUB = "github"
# Get a new token this long before the old one ends.
EARLY_SECONDS = 300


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
    ) -> None:
        self.client_id = client_id
        self.site = site
        self.api = api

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

    def __init__(self, pool: AsyncConnectionPool, key: str, github: GitHubSignIn) -> None:
        self.pool = pool
        self.github = github
        # The first key encrypts. The others only read what was encrypted before a change of key.
        self.box = MultiFernet([Fernet(part.strip()) for part in key.split(",")])

    async def save(self, user_id: str, account: str, tokens: dict[str, Any]) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "insert into sign_ins (user_id, service, account, secret) values (%s, %s, %s, %s) "
                "on conflict (user_id, service) do update set account = excluded.account, "
                "secret = excluded.secret, connected_at = now()",
                (user_id, GITHUB, account, self._seal(user_id, tokens)),
            )

    async def forget(self, user_id: str) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "delete from sign_ins where user_id = %s and service = %s", (user_id, GITHUB)
            )
            return cur.rowcount == 1

    async def people(self) -> list[str]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("select distinct user_id from sign_ins")
            return [row["user_id"] for row in await cur.fetchall()]

    async def token(self, user_id: str) -> str:
        """A token that works now. Raises NotConnected if there is none."""
        ended = False
        async with self.pool.connection() as conn, conn.transaction():
            # Locked, because GitHub takes each refresh token only once.
            cur = await conn.execute(
                "select secret from sign_ins where user_id = %s and service = %s for update",
                (user_id, GITHUB),
            )
            row = await cur.fetchone()
            tokens = self._open(user_id, row["secret"]) if row else None
            if tokens and tokens.get("ends_at", float("inf")) < time.time() + EARLY_SECONDS:
                tokens = await self.github.renew(tokens["refresh_token"])
                if tokens:
                    await conn.execute(
                        "update sign_ins set secret = %s where user_id = %s and service = %s",
                        (self._seal(user_id, tokens), user_id, GITHUB),
                    )
                else:
                    ended = True
                    await conn.execute(
                        "delete from sign_ins where user_id = %s and service = %s",
                        (user_id, GITHUB),
                    )
        if tokens is None:
            what = "Their GitHub sign-in has ended" if ended else "They have not connected GitHub"
            raise NotConnected(f'{what}. They can do it by sending this message: "connect github".')
        return tokens["access_token"]

    def _seal(self, user_id: str, tokens: dict[str, Any]) -> bytes:
        kept = {
            name: tokens[name]
            for name in ("access_token", "refresh_token", "ends_at")
            if name in tokens
        }
        # With whose it is inside, so that a row moved to another person does not work for them.
        return self.box.encrypt(json.dumps([user_id, GITHUB, kept]).encode())

    def _open(self, user_id: str, secret: bytes) -> dict[str, Any] | None:
        try:
            owner, service, tokens = json.loads(self.box.decrypt(bytes(secret)))
        except InvalidToken:
            # Encrypted with a key that is no longer in the settings.
            return None
        return tokens if (owner, service) == (user_id, GITHUB) else None


def make_sign_ins(pool: AsyncConnectionPool, settings: Settings) -> SignIns | None:
    """None if this server has no sign-in set up."""
    if not settings.github_client_id:
        return None
    key = settings.encryption_key.get_secret_value()
    return SignIns(pool, key, GitHubSignIn(settings.github_client_id))


def _session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=20))
