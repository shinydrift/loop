"""The Postgres run queue. Every state change of a run or an action happens in this file."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from decimal import Decimal
from importlib.resources import files
from typing import Any
from uuid import NAMESPACE_OID, NAMESPACE_URL, UUID, uuid4, uuid5

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.errors import LockNotAvailable, UniqueViolation
from psycopg.rows import class_row, dict_row
from psycopg.types.json import Json
from psycopg_pool import AsyncConnectionPool

# Something to do in the transaction of a state change.
Step = Callable[[AsyncConnection], Awaitable[None]]

# Any fixed number: it stops two processes from migrating at once.
MIGRATION_LOCK = 5_066_700
# While a change waits for a table, everyone else waits behind it. So it gives up soon, and tries
# again a little later.
LOCK_SECONDS = 3
LOCK_TRIES = 20
LOCK_PAUSE = 2

GITHUB_URL = "https://api.githubcopilot.com/mcp/"
# In place of a person, for what came with loop.
SHIPPED = "loop"


class IdempotencyConflict(Exception):
    """The idempotency key was already used for a different request."""


class CannotAsk(Exception):
    """No agent can be asked in this run. The message is meant for the assistant."""


class NotPending(Exception):
    """The action was already decided, or its run is over."""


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
    stop_requested: bool
    requested_by: str | None
    schedule_id: UUID | None
    delivered_at: datetime | None
    agent: str
    post_to: str | None
    part: int | None
    purpose: str | None
    notes: str | None
    outside_text: bool
    asked_by: UUID | None
    # Whether its answer can be followed while it is written. See live.py.
    is_live: bool


@dataclass(frozen=True)
class Action:
    id: UUID
    run_id: UUID
    tool_call_id: str
    tool: str
    args: dict[str, Any]
    status: str
    note: str | None
    result: str | None
    created_at: datetime
    decided_at: datetime | None
    decided_by: str | None
    announced_at: datetime | None
    # What it would do, if that can be known: "text" for the person, and what else the tool needs.
    preview: dict[str, Any] | None = None


@dataclass(frozen=True)
class Event:
    id: int
    run_id: UUID
    created_at: datetime
    kind: str
    detail: dict[str, Any]
    cost_usd: Decimal | None


def columns(kind: type, of: str = "") -> str:
    """The columns that a dataclass holds, for a query.

    Never "*": an update can add a column while programs of the version before still run. They would
    get a value that they have no place for, and Postgres refuses their prepared statements.
    """
    return ", ".join(f"{of}{field.name}" for field in fields(kind))


RUN, ACTION, EVENT = columns(Run), columns(Action), columns(Event)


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
    """Apply the numbered files in migrations/ that this database has not had yet."""
    folder = files("loop_server").joinpath("migrations")
    scripts = sorted(folder.iterdir(), key=lambda script: script.name)
    async with await AsyncConnection.connect(
        database_url, autocommit=True, prepare_threshold=0, row_factory=dict_row
    ) as conn:
        await conn.execute("select pg_advisory_lock(%s)", (MIGRATION_LOCK,))
        await conn.execute("create table if not exists migrations (name text primary key)")
        cur = await conn.execute("select name from migrations")
        applied = {row["name"] for row in await cur.fetchall()}
        for script in scripts:
            if not script.name.endswith(".sql") or script.name in applied:
                continue
            await _apply(conn, script.name, script.read_text(), AFTER.get(script.name))
        await AsyncPostgresSaver(conn).setup()


async def add_github(conn: AsyncConnection) -> None:
    """The connection that every server has from the start, with the tools that agents may use there
    until an admin decides otherwise. All of them only read."""
    id = uuid5(NAMESPACE_URL, GITHUB_URL)
    await conn.execute(
        "insert into connections (id, name, url, sign_in, added_by) "
        "values (%s, 'github', %s, 'github', %s)",
        (id, GITHUB_URL, SHIPPED),
    )
    tools = json.loads(files("loop_server").joinpath("github_tools.json").read_text())
    for tool in tools:
        await conn.execute(
            "insert into connection_tools (connection_id, name, tool, mode, set_by) "
            "values (%s, %s, %s, 'always', %s)",
            (id, tool["name"], Json(tool), SHIPPED),
        )


# What a file cannot do by itself, in the same transaction.
AFTER: dict[str, Step] = {"045_tool_modes.sql": add_github}


async def _apply(conn: AsyncConnection, name: str, script: str, after: Step | None = None) -> None:
    for tries_left in reversed(range(LOCK_TRIES)):
        try:
            async with conn.transaction():
                await conn.execute(f"set local lock_timeout = '{LOCK_SECONDS}s'")
                # A file holds several statements, which a prepared statement cannot.
                await conn.execute(script, prepare=False)
                if after:
                    await after(conn)
                await conn.execute("insert into migrations values (%s)", (name,))
            return
        except LockNotAvailable:
            if not tries_left:
                raise
        await asyncio.sleep(LOCK_PAUSE)


async def log_event(
    conn: AsyncConnection, run_id: UUID, kind: str, cost: Decimal | None = None, **detail: Any
) -> None:
    await conn.execute(
        "insert into run_events (run_id, kind, detail, cost_usd) values (%s, %s, %s, %s)",
        (run_id, kind, Json(detail), cost),
    )


async def note_outside_text(conn: AsyncConnection, run_id: UUID, source: str = "other") -> None:
    """Remember that this run is about to read what others wrote. See 013_outside_text.sql.

    source: the connection that the text comes from, if it is one.
    """
    others = "array_remove(outside_from, %(source)s::text)"
    add = f"outside_text = true, outside_from = {others} || %(source)s::text"
    # The thread before the run, as everywhere, so that calls at the same moment cannot block each
    # other. The run needs what the first part returns, so that part is always first.
    await conn.execute(
        f"with t as (update threads set {add} "
        "where id = (select thread_id from runs where id = %(run)s) returning id) "
        f"update runs set {add} where id = %(run)s and thread_id = (select id from t)",
        {"source": source, "run": run_id},
    )


def clean(text: str) -> str:
    # Postgres text cannot hold this character.
    return text.replace("\0", "")


async def insert_run(
    conn: AsyncConnection,
    thread_id: UUID,
    message: str,
    idempotency_key: str | None = None,
    requested_by: str | None = None,
    schedule_id: UUID | None = None,
    agent: str = "assistant",
    is_live: bool = False,
) -> Run | None:
    """Add a run inside the caller's transaction. None means the key was already used."""
    # Updating the thread row locks it, so seq order is commit order in a thread.
    await conn.execute(
        "insert into threads (id) values (%s) on conflict (id) do update set id = excluded.id",
        (thread_id,),
    )
    cur = conn.cursor(row_factory=class_row(Run))
    await cur.execute(
        f"""
        insert into runs (id, thread_id, message, idempotency_key, requested_by, schedule_id,
                          agent, is_live)
        values (%s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (idempotency_key) do nothing
        returning {RUN}
        """,
        (
            *(uuid4(), thread_id, clean(message), idempotency_key, requested_by, schedule_id),
            *(agent, is_live),
        ),
    )
    return await cur.fetchone()


# How many agents one run may ask.
MAX_ASKED = 5

# Whether a run has to wait for a person, or for an agent that it asked.
_HELD = """(exists (select 1 from actions where run_id = runs.id and status = 'pending')
            or exists (select 1 from runs asked
                       where asked.asked_by = runs.id and asked.finished_at is null))"""


async def _wake_asker(conn: AsyncConnection, run_id: UUID) -> None:
    """Let the run go on that asked this one, which is over now, if there is one."""
    # The lock first, so that this and wait(), or the end of another run that it asked, see what
    # the other did. Always the asked run before the one that asked.
    cur = await conn.execute(
        "select id from runs where id = (select asked_by from runs where id = %s) for update",
        (run_id,),
    )
    if asker := await cur.fetchone():
        await conn.execute(
            "update runs set status = 'queued', available_at = now() "
            f"where id = %s and status = 'waiting' and not {_HELD}",
            (asker["id"],),
        )


# Who shares the workers and the daily limit with others: a person, or all strangers together, who
# start runs by email or a pull request. Null is the API without a person.
_SHARE = """case when r.agent = 'email' or exists (select 1 from emails m where m.run_id = r.id)
                  or exists (select 1 from pull_requests p where p.run_id = r.id)
             then 'outside' else r.requested_by end"""


# Whether the run of an action (a) was started by an email or a pull request.
FROM_STRANGERS = """(exists (select 1 from emails m where m.run_id = a.run_id)
                     or exists (select 1 from pull_requests p where p.run_id = a.run_id))"""
# So long such a run waits for a person's answer.
STRANGERS_HOURS = 4


# Workers that look at the same moment pass over what another one is taking. So each looks at a few.
CONSIDERED = 50


class RunQueue:
    # Whether all runs are for whoever runs this server.
    is_all_theirs = False

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def enqueue(
        self,
        message: str,
        thread_id: UUID | None = None,
        idempotency_key: str | None = None,
        requested_by: str | None = None,
        agent: str = "assistant",
        others_wrote: bool = False,
        is_live: bool = False,
        also: Callable[[AsyncConnection, UUID], Awaitable[None]] | None = None,
    ) -> Run:
        """Add a run. Repeating an idempotency key returns the first run.

        others_wrote says that the message quotes people who did not ask for anything.
        also: saves what belongs to a new run before a worker can take it.
        """
        new_thread = thread_id or uuid4()
        async with self.pool.connection() as conn, conn.transaction():
            run = await insert_run(
                *(conn, new_thread, message, idempotency_key, requested_by),
                agent=agent,
                is_live=is_live,
            )
            if run and others_wrote:
                await note_outside_text(conn, run.id)
            if run and also:
                await also(conn, run.id)
            if run:
                return run
            cur = conn.cursor(row_factory=class_row(Run))
            await cur.execute(
                f"select {RUN} from runs where idempotency_key = %s", (idempotency_key,)
            )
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
            await cur.execute(f"select {RUN} from runs where id = %s", (run_id,))
            return await cur.fetchone()

    async def list_thread(self, thread_id: UUID) -> list[Run]:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Run))
            await cur.execute(
                f"select {RUN} from runs where thread_id = %s order by seq", (thread_id,)
            )
            return await cur.fetchall()

    async def claim(
        self,
        lease_seconds: float,
        max_attempts: int,
        holds: Sequence[UUID] = (),
        most_for_one: int | None = None,
    ) -> Run | None:
        """Lease the next run: a due queued one, or one whose worker went silent.

        Only the oldest unfinished run of a thread is eligible, so a thread's
        messages are handled one at a time and in order. Among those, whoever has the fewest
        runs going on is next, so that nobody has to wait for all that someone else asked for.

        holds: the runs that this worker has already. It takes at most most_for_one for one person,
        and so keeps a place for the others.
        """
        due = """(r.finished_at is null and not r.stop_requested
                  and (r.status = 'queued' and r.available_at <= now()
                       or r.status = 'running' and r.lease_expires_at < now()))"""
        async with self.pool.connection() as conn:
            await self._end_abandoned(conn, max_attempts)
            try:
                async with conn.transaction():
                    cur = conn.cursor(row_factory=class_row(Run))
                    await cur.execute(
                        f"""
                        with unfinished as (
                            select r.id, r.seq, r.available_at, {_SHARE} as share, {due} as is_due,
                                   r.status = 'running' and r.lease_expires_at >= now() as is_held,
                                   r.seq = min(r.seq) over (partition by r.thread_id) as is_first
                            from runs r where r.finished_at is null
                        ), counted as (
                            select id, seq, available_at, is_first and is_due as is_next,
                                   count(*) filter (where is_held) over theirs as runs,
                                   count(*) filter (where is_held and id = any(%(holds)s))
                                       over theirs as here
                            from unfinished window theirs as (partition by share)
                        ), next as materialized (
                            select id, seq, available_at, runs from counted
                            where is_next and here < %(most)s
                            order by runs, available_at, seq limit {CONSIDERED}
                        )
                        update runs
                        set status = 'running', attempt = attempt + 1, lease_token = %(token)s,
                            lease_expires_at = now() + make_interval(secs => %(lease)s)
                        where id = (
                            select r.id from next join runs r on r.id = next.id
                            -- Again, as another worker can have taken it since.
                            where {due}
                            order by next.runs, next.available_at, next.seq
                            limit 1
                            for update of r skip locked)
                        returning {RUN}
                        """,
                        {
                            "token": uuid4(),
                            "lease": lease_seconds,
                            "holds": list(holds),
                            "most": len(holds) + 1 if most_for_one is None else most_for_one,
                        },
                    )
                    run = await cur.fetchone()
                    if run:
                        await log_event(conn, run.id, "started", attempt=run.attempt)
                    return run
            except UniqueViolation:
                return None

    async def _end_abandoned(self, conn: AsyncConnection, max_attempts: int) -> None:
        """End runs that no worker will: ones asked to stop, and ones that keep killing workers."""
        async with conn.transaction():
            cur = await conn.execute(
                """
                update runs
                set status = case when stop_requested then 'stopped' else 'failed' end,
                    error = case when stop_requested then error else
                        coalesce(error, 'worker stopped responding on every attempt') end,
                    finished_at = now(), lease_token = null, lease_expires_at = null
                where id in (
                    select id from runs
                    where finished_at is null
                      and (status <> 'running' or lease_expires_at < now())
                      and (stop_requested or (status = 'running' and attempt >= %s))
                    for update skip locked)
                returning id, status, error
                """,
                (max_attempts,),
            )
            for row in await cur.fetchall():
                await self._cancel_actions(conn, row["id"])
                await log_event(conn, row["id"], row["status"], error=row["error"])
                await _wake_asker(conn, row["id"])

    async def renew(self, run: Run, lease_seconds: float) -> str:
        """Extend the lease. Says "held", "stop" when asked to stop, or "lost"."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "update runs set lease_expires_at = now() + make_interval(secs => %s) "
                "where id = %s and lease_token = %s returning stop_requested",
                (lease_seconds, run.id, run.lease_token),
            )
            row = await cur.fetchone()
        if row is None:
            return "lost"
        return "stop" if row["stop_requested"] else "held"

    async def succeed(self, run: Run, output: str, also: Step | None = None) -> bool:
        """Save the answer, and with it whatever "also" does, so that nothing comes in between."""
        return await self._give_up_lease(
            run,
            "status = 'succeeded', output = %s, error = null, finished_at = now()",
            (clean(output),),
            "succeeded",
            also=also,
        )

    async def fail(self, run: Run, error: str) -> bool:
        failed = await self._give_up_lease(
            run,
            "status = 'failed', error = %s, finished_at = now()",
            (clean(error),),
            "failed",
            error=error,
        )
        if failed:
            await self._stop_asked(run.id)
        return failed

    async def retry(self, run: Run, error: str, delay_seconds: float) -> bool:
        return await self._give_up_lease(
            run,
            "status = 'queued', error = %s, available_at = now() + make_interval(secs => %s)",
            (clean(error), delay_seconds),
            "retry_scheduled",
            error=error,
            delay_seconds=delay_seconds,
        )

    async def put_off(self, run: Run, error: str, until: datetime) -> bool:
        """Leave the run for when a limit starts over, without using up an attempt."""
        return await self._give_up_lease(
            run,
            "status = 'queued', attempt = attempt - 1, error = %s, available_at = %s",
            (clean(error), until),
            "limit_reached",
            error=error,
            until=until.isoformat(),
        )

    async def days_put_off(self, run_id: UUID) -> int:
        """On how many days before today a limit stopped this run."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select count(distinct date_trunc('day', created_at, 'UTC')) as days "
                "from run_events where run_id = %s and kind = 'limit_reached' "
                "and created_at < date_trunc('day', now(), 'UTC')",
                (run_id,),
            )
            return (await cur.fetchone())["days"]

    async def try_put_off(self) -> int:
        """Let the runs try again that wait for a limit, as someone may have raised it."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "update runs set available_at = now() where finished_at is null "
                "and status = 'queued' and available_at > now() and exists ("
                "select 1 from run_events where run_id = runs.id and kind = 'limit_reached')"
            )
            return cur.rowcount

    async def silent_calls(self, run_id: UUID) -> int:
        """How often the model did not answer this run since it last did."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select count(*) as calls from run_events where run_id = %(run)s "
                "and kind = 'model_call_failed' and (detail->>'silent')::boolean "
                "and id > coalesce((select max(id) from run_events "
                "where run_id = %(run)s and kind = 'model_call'), 0)",
                {"run": run_id},
            )
            return (await cur.fetchone())["calls"]

    async def release(self, run: Run) -> bool:
        """Hand the run back on a clean shutdown, without using up an attempt."""
        return await self._give_up_lease(
            run, "status = 'queued', attempt = attempt - 1, available_at = now()", (), "released"
        )

    async def wait(self, run: Run) -> bool:
        """Park the run until a person has decided on every pending action, and every agent that it
        asked is done."""
        # The attempt count starts over: getting this far was progress, not a failure.
        return await self._give_up_lease(
            run,
            "attempt = 0, available_at = now(), "
            f"status = case when {_HELD} then 'waiting' else 'queued' end",
            (),
            "waiting",
        )

    async def mark_stopped(self, run: Run) -> bool:
        return await self._give_up_lease(
            run, "status = 'stopped', finished_at = now()", (), "stopped"
        )

    async def _give_up_lease(
        self,
        run: Run,
        assignments: str,
        values: tuple,
        event: str,
        also: Step | None = None,
        **detail: Any,
    ) -> bool:
        async with self.pool.connection() as conn, conn.transaction():
            if also:
                # The thread before the run, in the same order as everything else locks them.
                await conn.execute(
                    "select 1 from threads where id = %s for update", (run.thread_id,)
                )
            # Matching the token keeps a worker that lost its lease from changing the run.
            # Taking the row lock first makes wait() see any decision made just before it.
            cur = await conn.execute(
                "select 1 from runs where id = %s and lease_token = %s for update",
                (run.id, run.lease_token),
            )
            if await cur.fetchone() is None:
                return False
            await conn.execute(
                f"update runs set {assignments}, lease_token = null, lease_expires_at = null "
                "where id = %s",
                (*values, run.id),
            )
            if event == "stopped":
                await self._cancel_actions(conn, run.id)
            await log_event(conn, run.id, event, **detail)
            if event in ("succeeded", "failed", "stopped"):
                await _wake_asker(conn, run.id)
            if also:
                await also(conn)
            return True

    async def asked(self, run_id: UUID, call_id: str, name: str, question: str) -> Run | None:
        """The run that this call made, if it was made before."""
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Run))
            await cur.execute(
                f"select {RUN} from runs where idempotency_key = %s",
                (_asking_key(run_id, call_id, name, question),),
            )
            return await cur.fetchone()

    async def ask(
        self, run_id: UUID, call_id: str, name: str, question: str, message: str, agent: str
    ) -> Run:
        """Have an agent answer a question for a run, which then has to wait() for it."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=class_row(Run))
            # The lock makes stop() come before this, or find the new run.
            await cur.execute(f"select {RUN} from runs where id = %s for update", (run_id,))
            asker = await cur.fetchone()
            if asker.stop_requested or asker.finished_at:
                raise CannotAsk("this run was stopped.")
            if asker.asked_by:
                raise CannotAsk("an agent that was asked cannot ask another one.")
            before = await conn.execute(
                "select count(*) as n from runs where asked_by = %s", (run_id,)
            )
            if (await before.fetchone())["n"] >= MAX_ASKED:
                raise CannotAsk(f"at most {MAX_ASKED} questions for one message.")
            key = _asking_key(run_id, call_id, name, question)
            # In a conversation of its own, so that it sees nothing but the question.
            made = await insert_run(conn, uuid4(), message, key, asker.requested_by, agent=agent)
            await conn.execute("update runs set asked_by = %s where id = %s", (run_id, made.id))
            if asker.outside_text:
                # It could have talked the assistant into the question.
                await note_outside_text(conn, made.id)
            await log_event(
                conn, run_id, "agent_asked", agent=name, asked=str(made.id), call=call_id
            )
            return made

    async def _stop_asked(self, run_id: UUID) -> None:
        """Stop what a run asked for that nobody waits for any more."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select id from runs where asked_by = %s and finished_at is null", (run_id,)
            )
            rows = await cur.fetchall()
        for row in rows:
            await self.stop(row["id"])

    async def stop(self, run_id: UUID) -> Run | None:
        """Stop a run, and the agents that it asked. One that is running stops when its worker
        next checks in."""
        run = await self._stop(run_id)
        await self._stop_asked(run_id)
        return run

    async def _stop(self, run_id: UUID) -> Run | None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=class_row(Run))
            await cur.execute(f"select {RUN} from runs where id = %s for update", (run_id,))
            run = await cur.fetchone()
            if run is None or run.finished_at or run.stop_requested:
                return run
            await log_event(conn, run_id, "stop_requested")
            if run.status == "running":
                await cur.execute(
                    f"update runs set stop_requested = true where id = %s returning {RUN}",
                    (run_id,),
                )
                return await cur.fetchone()
            await self._cancel_actions(conn, run_id)
            await log_event(conn, run_id, "stopped")
            await cur.execute(
                "update runs set stop_requested = true, status = 'stopped', finished_at = now() "
                f"where id = %s returning {RUN}",
                (run_id,),
            )
            stopped = await cur.fetchone()
            await _wake_asker(conn, run_id)
            return stopped

    async def stop_thread(self, thread_id: UUID) -> int:
        """Stop everything unfinished in a thread. Returns how many runs people see of that."""
        unfinished = [run for run in await self.list_thread(thread_id) if not run.finished_at]
        # Newest first, so that stopping one run does not let the next one start.
        for run in reversed(unfinished):
            await self.stop(run.id)
        return sum(run.purpose is None for run in unfinished)

    async def _cancel_actions(self, conn: AsyncConnection, run_id: UUID) -> None:
        await conn.execute(
            "update actions set status = 'cancelled' "
            "where run_id = %s and status in ('pending', 'approved')",
            (run_id,),
        )

    async def has_outside_text(self, run_id: UUID, besides: str | None = None) -> bool:
        """besides: a connection whose own text does not count."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select outside_text and (%(but)s::text is null or outside_from <> "
                "array[%(but)s::text]) as has from runs where id = %(run)s",
                {"but": besides, "run": run_id},
            )
            return (await cur.fetchone())["has"]

    async def can_ask(self, run_id: UUID) -> bool:
        """Whether a question gets to a person. Not from an agent that ran by its schedule, which
        has no conversation until its answer is posted."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select r.post_to is null or exists (select 1 from slack_conversations c "
                "where c.thread_id = r.thread_id) as can from runs r where r.id = %s",
                (run_id,),
            )
            return (await cur.fetchone())["can"]

    async def preview_of(self, run_id: UUID, tool_call_id: str) -> dict[str, Any]:
        """What the person was shown when they were asked about this call."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select preview from actions where run_id = %s and tool_call_id = %s",
                (run_id, tool_call_id),
            )
            return (await cur.fetchone())["preview"]

    async def was_proposed(self, run_id: UUID, tool_call_id: str) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select 1 from actions where run_id = %s and tool_call_id = %s",
                (run_id, tool_call_id),
            )
            return await cur.fetchone() is not None

    async def propose_action(
        self, run_id: UUID, tool_call_id: str, tool: str, args: dict, preview: dict | None = None
    ) -> Action:
        """Record a tool call that needs approval, or return the record it already has."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=class_row(Action))
            await cur.execute(
                "insert into actions (id, run_id, tool_call_id, tool, args, preview) "
                "values (%s, %s, %s, %s, %s, %s) on conflict (run_id, tool_call_id) do nothing "
                f"returning {ACTION}",
                (uuid4(), run_id, tool_call_id, tool, Json(args), preview and Json(preview)),
            )
            if action := await cur.fetchone():
                await log_event(
                    conn,
                    run_id,
                    "approval_requested",
                    action_id=str(action.id),
                    tool=tool,
                    args=args,
                )
                return action
            await cur.execute(
                f"select {ACTION} from actions where run_id = %s and tool_call_id = %s",
                (run_id, tool_call_id),
            )
            return await cur.fetchone()

    async def decide(
        self,
        run_id: UUID,
        action_id: UUID,
        approve: bool,
        note: str | None = None,
        decided_by: str | None = None,
    ) -> Action | None:
        """Record a person's decision, and continue the run once nothing is pending."""
        status = "approved" if approve else "rejected"
        return await self._answer(run_id, action_id, status, note, decided_by)

    async def _answer(
        self,
        run_id: UUID,
        action_id: UUID,
        status: str,
        note: str | None = None,
        decided_by: str | None = None,
    ) -> Action | None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "select finished_at, stop_requested from runs where id = %s for update", (run_id,)
            )
            run = await cur.fetchone()
            cur = conn.cursor(row_factory=class_row(Action))
            await cur.execute(
                f"select {ACTION} from actions where id = %s and run_id = %s", (action_id, run_id)
            )
            action = await cur.fetchone()
            if action is None:
                return None
            if action.status != "pending" or run["finished_at"] or run["stop_requested"]:
                raise NotPending
            await cur.execute(
                "update actions set status = %s, note = %s, decided_by = %s, decided_at = now() "
                f"where id = %s returning {ACTION}",
                (status, note, decided_by, action_id),
            )
            action = await cur.fetchone()
            await log_event(
                conn, run_id, status, action_id=str(action_id), note=note, by=decided_by
            )
            await conn.execute(
                "update runs set status = 'queued', available_at = now() "
                f"where id = %s and status = 'waiting' and not {_HELD}",
                (run_id,),
            )
            return action

    async def begin_action(self, action: Action) -> bool:
        """Claim an approved action. Succeeds once, and never after a stop."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "update actions set status = 'executing' from runs "
                "where actions.id = %s and actions.status = 'approved' "
                "and runs.id = actions.run_id and not runs.stop_requested",
                (action.id,),
            )
            return cur.rowcount == 1

    async def finish_action(self, action: Action, status: str, result: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "update actions set status = %s, result = %s where id = %s",
                (status, clean(result), action.id),
            )

    async def list_actions(self, run_id: UUID) -> list[Action]:
        """Those of a run, and of the agents that it asked."""
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Action))
            await cur.execute(
                f"select {columns(Action, 'a.')} from actions a join runs r on r.id = a.run_id "
                "where %s in (r.id, r.asked_by) order by a.created_at, a.id",
                (run_id,),
            )
            return await cur.fetchall()

    async def log(
        self, run_id: UUID, kind: str, cost: Decimal | None = None, **detail: Any
    ) -> None:
        async with self.pool.connection() as conn:
            await log_event(conn, run_id, kind, cost, **detail)

    async def list_events(self, run_id: UUID) -> list[Event]:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Event))
            await cur.execute(
                f"select {EVENT} from run_events where run_id = %s order by id", (run_id,)
            )
            return await cur.fetchall()

    async def expire_actions(self, hours: float) -> int:
        """Take silence for a no, so that a conversation does not wait forever.

        Sooner where an email or a pull request started the run, as its draft or summary waits.
        """
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"""
                select a.id, a.run_id from actions a where a.status = 'pending'
                  and a.created_at < now() - make_interval(secs => case
                      when {FROM_STRANGERS} then least(%(most)s, %(strangers)s)
                      else %(most)s end * 3600)
                """,
                {"most": hours, "strangers": STRANGERS_HOURS},
            )
            old = await cur.fetchall()
        expired = 0
        for row in old:
            try:
                await self._answer(row["run_id"], row["id"], "expired")
                expired += 1
            except NotPending:
                pass  # Someone answered just now, or the run was stopped.
        return expired

    async def expire(self, run_id: UUID, action_id: UUID) -> None:
        """Go on without an answer, as there is nobody to ask."""
        try:
            await self._answer(run_id, action_id, "expired")
        except NotPending:
            pass

    async def agent_of(self, thread_id: UUID) -> str | None:
        """The agent that a conversation began with. None if there is no such conversation."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select agent from runs where thread_id = %s order by seq limit 1", (thread_id,)
            )
            row = await cur.fetchone()
            return row["agent"] if row else None

    async def limits(self, conn: AsyncConnection | None = None) -> dict[str, Decimal]:
        """The spending limits that an admin set, by their names in the settings."""
        if conn is None:
            async with self.pool.connection() as conn:
                return await self.limits(conn)
        cur = await conn.execute("select limits from limit_versions order by seq desc limit 1")
        row = await cur.fetchone()
        return {name: Decimal(limit) for name, limit in row["limits"].items()} if row else {}

    async def spent_share(self, run_id: UUID) -> tuple[str | None, Decimal]:
        """Who has to share a part of the daily limit with this run, and what they spent today.

        "outside" is what strangers start, by email or a pull request. None is the API without a
        person.
        """
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"""
                with me as (select {_SHARE} as share from runs r where r.id = %s)
                select me.share, (
                    select coalesce(sum(e.cost_usd), 0)
                    from run_events e join runs r on r.id = e.run_id
                    where e.cost_usd is not null
                      and e.created_at >= date_trunc('day', now(), 'UTC')
                      and {_SHARE} = me.share) as spent
                from me
                """,
                (run_id,),
            )
            row = await cur.fetchone()
            return row["share"], row["spent"]

    async def works_for(self, run_id: UUID) -> str | None:
        """Whom a run is for. A new pull request can start one without a person, and then it is for
        the one that the agent runs as."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """
                select case when p.run_id is null then r.requested_by
                            else coalesce(v.runs_as, v.saved_by) end as person
                from runs r left join pull_requests p on p.run_id = r.id
                            left join custom_agent_versions v on r.agent = 'custom:' || v.id
                where r.id = %s
                """,
                (run_id,),
            )
            return (await cur.fetchone())["person"]

    async def spent(self, run_id: UUID) -> tuple[Decimal, Decimal, datetime]:
        """US dollars spent by this run, and by all runs since midnight UTC. And when that day ends.

        A run counts together with the agents that it asked.
        """
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """
                with first as (select coalesce(asked_by, id) as id from runs where id = %s)
                select
                    (select coalesce(sum(cost_usd), 0) from run_events where run_id in (
                        select r.id from runs r, first where first.id in (r.id, r.asked_by)
                    )) as run,
                    (select coalesce(sum(cost_usd), 0) from run_events
                     where cost_usd is not null
                       and created_at >= date_trunc('day', now(), 'UTC')) as day,
                    date_trunc('day', now(), 'UTC') + interval '24 hours' as ends
                """,
                (run_id,),
            )
            row = await cur.fetchone()
            return row["run"], row["day"], row["ends"]


def _asking_key(run_id: UUID, call_id: str, name: str, question: str) -> str:
    # With the question, as a model could use the id of a call twice.
    return f"ask:{run_id}:{uuid5(NAMESPACE_OID, clean(f'{call_id}:{name}:{question}'))}"
