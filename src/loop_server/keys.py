"""Keys for the API that people make for themselves. The database has only a hash of each."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from loop_server.custom import Refused

# So that people, and programs that look for lost secrets, can tell what it is.
PREFIX = "loop_"
DAYS = (7, 30, 90, 365)
MAX_KEYS = 20
MAX_NAME = 60


@dataclass(frozen=True)
class Key:
    id: UUID
    person: str
    name: str
    read_only: bool
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None


KEY = "id, person, name, read_only, created_at, expires_at, last_used_at"


class Keys:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def of(self, person: str) -> list[Key]:
        """Those that work, the newest first."""
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Key))
            await cur.execute(
                f"select {KEY} from api_keys where person = %s and expires_at > now() "
                "order by created_at desc",
                (person,),
            )
            return await cur.fetchall()

    async def make(self, person: str, name: str, days: int, read_only: bool) -> str:
        """The new key, which nobody can look up later. Raises Refused."""
        name = " ".join(name.replace("\0", "").split())
        if not name or len(name) > MAX_NAME:
            raise Refused(f"Say what the key is for, in at most {MAX_NAME} characters.")
        if days not in DAYS:
            raise Refused("Choose how long the key works.")
        if len(await self.of(person)) >= MAX_KEYS:
            raise Refused(f"One person can have {MAX_KEYS} keys. Remove one first.")
        secret = PREFIX + secrets.token_urlsafe(32)
        async with self.pool.connection() as conn:
            await conn.execute("delete from api_keys where expires_at < now()")
            await conn.execute(
                "insert into api_keys (id, person, name, key_hash, read_only, expires_at) "
                "values (%s, %s, %s, %s, %s, now() + make_interval(days => %s))",
                (uuid4(), person, name, _hash(secret), read_only, days),
            )
        return secret

    async def remove(self, person: str, id: UUID) -> None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "delete from api_keys where id = %s and person = %s", (id, person)
            )
            if not cur.rowcount:
                raise Refused("There is no such key.")

    async def find(self, secret: str) -> Key | None:
        """Whose key this is, if it works. Read each time, so that a removed one ends at once."""
        if not secret.startswith(PREFIX):
            return None
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Key))
            await cur.execute(
                f"select {KEY} from api_keys where key_hash = %s and expires_at > now()",
                (_hash(secret),),
            )
            key = await cur.fetchone()
            if key:
                # Not with each request, as nobody needs to know it that exactly.
                await conn.execute(
                    "update api_keys set last_used_at = now() where id = %s and "
                    "(last_used_at is null or last_used_at < now() - interval '1 minute')",
                    (key.id,),
                )
        return key


def _hash(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()
