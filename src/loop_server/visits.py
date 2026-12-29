"""Who is looking at loop's web application.

Google says who somebody is. Then their browser keeps a secret, of which the database has only a
hash.
"""

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg_pool import AsyncConnectionPool

from loop_server.looks import Look, looks

VISIT_DAYS = 7

# Whom loop knows: they have a role, or asked for something. Not whoever has a Google account.
_KNOWN = """
    select not exists (select 1 from leavers where person = %(person)s) and (
        exists (select 1 from roles where person = %(person)s)
        or exists (select 1 from runs where requested_by = %(person)s)) as known
"""
# Slack tells it with each message. See slack.py, which writes this line.
_TIMEZONE = r"""
    select substring(message from '^From [^\n]*, timezone ([^\s)]+)\):\n') as timezone from runs
    where requested_by = %s and message ~ '^From [^\n]*, timezone [^\s)]+\):\n'
    order by seq desc limit 1
"""


@dataclass(frozen=True)
class Visitor:
    person: str
    timezone: ZoneInfo
    is_admin: bool
    # Every form of theirs carries it. Another site can send a form too, but cannot know this.
    form_key: str = ""
    # What the agents that they may know of look like, as any page can name one.
    looks: Mapping[str, Look] = field(default_factory=dict, compare=False)


class Visits:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def begin(self, person: str) -> str | None:
        """The secret for this person's browser, or None if loop does not know them."""
        secret = secrets.token_urlsafe(32)
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("delete from visits where expires_at < now()")
            row = await (await conn.execute(_KNOWN, {"person": person})).fetchone()
            if not row["known"]:
                return None
            row = await (await conn.execute(_TIMEZONE, (person,))).fetchone()
            await conn.execute(
                "insert into visits values (%s, %s, %s, now() + make_interval(days => %s))",
                (_hash(secret), person, row["timezone"] if row else "UTC", VISIT_DAYS),
            )
        return secret

    async def visitor(self, secret: str) -> Visitor | None:
        """Read for each page, so that a role that was taken away counts at once."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select v.person, v.timezone, r.role from visits v "
                "left join roles r on r.person = v.person "
                "where v.visit_hash = %s and v.expires_at > now()",
                (_hash(secret),),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            is_admin = row["role"] == "admin"
            seen = await looks(conn, row["person"], is_admin)
        try:
            zone = ZoneInfo(row["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("UTC")
        return Visitor(row["person"], zone, is_admin, _form_key(secret), seen)

    async def end(self, secret: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute("delete from visits where visit_hash = %s", (_hash(secret),))


def _form_key(secret: str) -> str:
    return hashlib.sha256(f"form {secret}".encode()).hexdigest()


def _hash(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()
