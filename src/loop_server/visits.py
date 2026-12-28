"""Who is looking at loop's pages.

loop sends people a link in Slack, which knows who they are. It works once, and then their browser
keeps a secret of its own. The database has only a hash of each.
"""

import hashlib
import secrets
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg_pool import AsyncConnectionPool

LINK_MINUTES = 10
VISIT_DAYS = 7
OPEN_PATH = "/pages/open"


@dataclass(frozen=True)
class Visitor:
    person: str
    timezone: ZoneInfo
    is_admin: bool


class Visits:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def start_link(self, person: str, timezone: str = "UTC") -> str:
        """The path of the page that lets this person in."""
        link = secrets.token_urlsafe(32)
        async with self.pool.connection() as conn:
            await conn.execute(
                "insert into page_links values (%s, %s, %s, now() + make_interval(mins => %s)) "
                "on conflict (person) do update set link_hash = excluded.link_hash, "
                "timezone = excluded.timezone, expires_at = excluded.expires_at",
                (person, _hash(link), timezone, LINK_MINUTES),
            )
        return f"{OPEN_PATH}?link={link}"

    async def whose_link(self, link: str) -> str | None:
        """The person whose link this is. It goes on working."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select person from page_links where link_hash = %s and expires_at > now()",
                (_hash(link),),
            )
            row = await cur.fetchone()
        return row["person"] if row else None

    async def begin(self, link: str) -> str | None:
        """Use up a link. Returns the secret for the browser, or None if the link does not work."""
        secret = secrets.token_urlsafe(32)
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("delete from page_visits where expires_at < now()")
            cur = await conn.execute(
                "delete from page_links where link_hash = %s "
                "returning person, timezone, expires_at > now() as works",
                (_hash(link),),
            )
            row = await cur.fetchone()
            if row is None or not row["works"]:
                return None
            await conn.execute(
                "insert into page_visits values (%s, %s, %s, now() + make_interval(days => %s))",
                (_hash(secret), row["person"], row["timezone"], VISIT_DAYS),
            )
        return secret

    async def visitor(self, secret: str) -> Visitor | None:
        """Read for each page, so that a role that was taken away counts at once."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select v.person, v.timezone, r.role from page_visits v "
                "left join roles r on r.person = v.person "
                "where v.visit_hash = %s and v.expires_at > now()",
                (_hash(secret),),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        try:
            zone = ZoneInfo(row["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("UTC")
        return Visitor(row["person"], zone, row["role"] == "admin")

    async def end(self, secret: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute("delete from page_visits where visit_hash = %s", (_hash(secret),))


def _hash(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()
