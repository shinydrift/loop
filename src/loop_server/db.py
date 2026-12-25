"""The Postgres run queue. Every state change of a run happens in this file."""

from dataclasses import dataclass
from datetime import datetime
from importlib.resources import files
from uuid import UUID, uuid4

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
from psycopg.rows import class_row, dict_row
from psycopg_pool import AsyncConnectionPool

# Any fixed number: it stops two processes from migrating at once.
MIGRATION_LOCK = 5_066_700


class IdempotencyConflict(Exception):
    """The idempotency key was already used for a different request."""


@dataclass(frozen=True)
class Run:
    id: UUID
    seq: int
    thread_id: UUID
    status: str
    message: str
    output: str | None
    error: str | None
    attempt: int
    idempotency_key: str | None
    available_at: datetime
    lease_token: UUID | None
    lease_expires_at: datetime | None
    created_at: datetime
    finished_at: datetime | None


def open_pool(database_url: str, max_size: int = 10) -> AsyncConnectionPool:
    # These connection options are the ones AsyncPostgresSaver requires.
    return AsyncConnectionPool(
        database_url,
        min_size=1,
        max_size=max_size,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )


async def migrate(database_url: str) -> None:
    schema = files("loop_server").joinpath("schema.sql").read_text()
    async with await AsyncConnection.connect(
        database_url, autocommit=True, prepare_threshold=0, row_factory=dict_row
    ) as conn:
        await conn.execute("select pg_advisory_lock(%s)", (MIGRATION_LOCK,))
        # The schema holds several statements, which a prepared statement cannot.
        await conn.execute(schema, prepare=False)
        await AsyncPostgresSaver(conn).setup()


class RunQueue:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def enqueue(
        self, message: str, thread_id: UUID | None = None, idempotency_key: str | None = None
    ) -> Run:
        """Add a run. Repeating an idempotency key returns the first run."""
        new_thread = thread_id or uuid4()
        async with self.pool.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=class_row(Run))
            # Updating the thread row locks it, so seq order is commit order in a thread.
            await cur.execute(
                "insert into threads (id) values (%s) "
                "on conflict (id) do update set id = excluded.id",
                (new_thread,),
            )
            await cur.execute(
                """
                insert into runs (id, thread_id, message, idempotency_key)
                values (%s, %s, %s, %s)
                on conflict (idempotency_key) do nothing
                returning *
                """,
                (uuid4(), new_thread, message, idempotency_key),
            )
            if run := await cur.fetchone():
                return run
            await cur.execute("select * from runs where idempotency_key = %s", (idempotency_key,))
            run = await cur.fetchone()
            if run.message != message or (thread_id and run.thread_id != thread_id):
                raise IdempotencyConflict
            # Leaves no empty thread behind when the request did not name one.
            if thread_id is None:
                await cur.execute("delete from threads where id = %s", (new_thread,))
            return run

    async def get(self, run_id: UUID) -> Run | None:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Run))
            await cur.execute("select * from runs where id = %s", (run_id,))
            return await cur.fetchone()

    async def list_thread(self, thread_id: UUID) -> list[Run]:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Run))
            await cur.execute("select * from runs where thread_id = %s order by seq", (thread_id,))
            return await cur.fetchall()

    async def claim(self, lease_seconds: float, max_attempts: int) -> Run | None:
        """Lease the next run: a due queued one, or one whose worker went silent.

        Only the oldest unfinished run of a thread is eligible, so a thread's
        messages are handled one at a time and in order.
        """
        async with self.pool.connection() as conn:
            # A run that keeps taking its worker down must not do so forever.
            await conn.execute(
                """
                update runs
                set status = 'failed', finished_at = now(), lease_token = null,
                    lease_expires_at = null,
                    error = coalesce(error, 'worker stopped responding on every attempt')
                where status = 'running' and lease_expires_at < now() and attempt >= %s
                """,
                (max_attempts,),
            )
            cur = conn.cursor(row_factory=class_row(Run))
            try:
                await cur.execute(
                    """
                    update runs
                    set status = 'running', attempt = attempt + 1, lease_token = %s,
                        lease_expires_at = now() + make_interval(secs => %s)
                    where id = (
                        select r.id from runs r
                        where ((r.status = 'queued' and r.available_at <= now())
                               or (r.status = 'running' and r.lease_expires_at < now()))
                          and not exists (
                              select 1 from runs earlier
                              where earlier.thread_id = r.thread_id
                                and earlier.seq < r.seq
                                and earlier.status in ('queued', 'running'))
                        order by r.available_at, r.seq
                        limit 1
                        for update of r skip locked)
                    returning *
                    """,
                    (uuid4(), lease_seconds),
                )
            except UniqueViolation:
                return None
            return await cur.fetchone()

    async def renew(self, run: Run, lease_seconds: float) -> bool:
        """Extend the lease. False means another worker owns the run now."""
        return await self._update_leased(
            run, "lease_expires_at = now() + make_interval(secs => %s)", (lease_seconds,)
        )

    async def succeed(self, run: Run, output: str) -> bool:
        return await self._update_leased(
            run,
            "status = 'succeeded', output = %s, error = null, finished_at = now(), "
            "lease_token = null, lease_expires_at = null",
            (output,),
        )

    async def fail(self, run: Run, error: str) -> bool:
        return await self._update_leased(
            run,
            "status = 'failed', error = %s, finished_at = now(), "
            "lease_token = null, lease_expires_at = null",
            (error,),
        )

    async def retry(self, run: Run, error: str, delay_seconds: float) -> bool:
        return await self._update_leased(
            run,
            "status = 'queued', error = %s, available_at = now() + make_interval(secs => %s), "
            "lease_token = null, lease_expires_at = null",
            (error, delay_seconds),
        )

    async def release(self, run: Run) -> bool:
        """Hand the run back on a clean shutdown, without using up an attempt."""
        return await self._update_leased(
            run,
            "status = 'queued', attempt = attempt - 1, available_at = now(), "
            "lease_token = null, lease_expires_at = null",
            (),
        )

    async def _update_leased(self, run: Run, assignments: str, values: tuple) -> bool:
        # Matching the token keeps a worker that lost its lease from changing the run.
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"update runs set {assignments} where id = %s and lease_token = %s",
                (*values, run.id, run.lease_token),
            )
            return cur.rowcount == 1
