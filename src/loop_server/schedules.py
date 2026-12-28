"""Work booked for later: the schedules table and the tools the agent books with."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import islice, pairwise
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cronsim import CronSim, CronSimError
from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from loop_server.db import clean, columns, insert_run
from loop_server.guard import current_run_id

MAX_PER_THREAD = 20
MIN_GAP = timedelta(hours=1)
MAX_MINUTES = 366 * 24 * 60
SHOWN_TIME = "%a %d %b %Y %H:%M"

# The schedules that a run may see and cancel: those of its own conversation, so that a channel
# never shows another's. A DM belongs to one person, who may book in one thread of it and cancel in
# the next, so there it is the whole DM.
IN_REACH = """
thread_id in (
    select thread_id from runs where id = %(run)s
    union
    select other.thread_id from runs r
    join slack_conversations here on here.thread_id = r.thread_id and here.channel like 'D%%'
    join slack_conversations other on other.channel = here.channel
    where r.id = %(run)s)
"""


class BadSchedule(Exception):
    """The request cannot be booked. The message is meant for the agent."""


@dataclass(frozen=True)
class Schedule:
    id: UUID
    thread_id: UUID
    task: str
    requested_by: str | None
    cron: str | None
    timezone: str
    next_at: datetime
    created_at: datetime
    ended_at: datetime | None
    booking_key: str

    def describe(self) -> str:
        when = self.next_at.astimezone(ZoneInfo(self.timezone)).strftime(SHOWN_TIME)
        repeats = f", repeats ({self.cron})" if self.cron else ""
        return f"{self.id}: {when} {self.timezone}{repeats}: {self.task}"


SCHEDULE = columns(Schedule)


def time_at(at: str, timezone: str, now: datetime) -> datetime:
    """A date and time on the clocks of a timezone. Not in the past, or over a year off."""
    try:
        there = datetime.fromisoformat(at.strip())
    except ValueError:
        there = None
    if there is None or there.tzinfo or len(at.strip()) < len("2027-01-31 09:00"):
        raise BadSchedule(
            "Write at as a date and time without an offset, such as 2027-01-31 09:00."
        )
    when = there.replace(tzinfo=ZoneInfo(timezone)).astimezone(UTC)
    if not now < when <= now + timedelta(minutes=MAX_MINUTES):
        clock = now.astimezone(ZoneInfo(timezone)).strftime(SHOWN_TIME)
        raise BadSchedule(
            f"{at} is not within the next year. It is {clock} in {timezone} now. Work out the date "
            "from that."
        )
    return when


def next_time(cron: str, timezone: str, after: datetime) -> datetime:
    return next(CronSim(cron, after.astimezone(ZoneInfo(timezone)))).astimezone(UTC)


def check_cron(cron: str, timezone: str, now: datetime) -> None:
    if len(cron.split()) != 5:
        raise BadSchedule("cron needs exactly five fields.")
    try:
        # Enough runs to notice an uneven pattern such as "0,5 9 * * *".
        times = [
            t.astimezone(UTC) for t in islice(CronSim(cron, now.astimezone(ZoneInfo(timezone))), 50)
        ]
    except CronSimError as error:
        raise BadSchedule(f"Not a valid cron expression: {error}") from None
    if not times:
        raise BadSchedule("That cron expression never comes due.")
    if any(later - earlier < MIN_GAP for earlier, later in pairwise(times)):
        raise BadSchedule("Repeating work can run at most once an hour.")


class Schedules:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def book(
        self,
        run_id: UUID,
        booking_key: str,
        task: str,
        in_minutes: int | None,
        cron: str | None,
        timezone: str | None,
        at: str | None = None,
    ) -> Schedule:
        """Book work in the thread of a run, for the person that run works for."""
        now = datetime.now(UTC)
        if sum(given is not None for given in (in_minutes, at, cron)) != 1:
            raise BadSchedule("Give exactly one of in_minutes, at and cron.")
        if at is not None and timezone is None:
            raise BadSchedule(
                "Say in which timezone at is: that of the person, unless they say so."
            )
        timezone = timezone or "UTC"
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise BadSchedule(f"Unknown timezone: {timezone}") from None
        if at is not None:
            next_at = time_at(at, timezone, now)
        elif cron is None:
            if not 1 <= in_minutes <= MAX_MINUTES:
                raise BadSchedule(f"in_minutes must be between 1 and {MAX_MINUTES}.")
            next_at = now + timedelta(minutes=in_minutes)
        else:
            check_cron(cron, timezone, now)
            next_at = next_time(cron, timezone, now)

        async with self.pool.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=class_row(Schedule))
            await cur.execute(
                f"select {SCHEDULE} from schedules where booking_key = %s", (booking_key,)
            )
            if booked := await cur.fetchone():
                return booked
            # Locking the thread keeps two bookings from both taking the last place.
            await conn.execute(
                "select 1 from threads where id = (select thread_id from runs where id = %s) "
                "for update",
                (run_id,),
            )
            await cur.execute(
                f"""
                insert into schedules (id, thread_id, task, requested_by, cron, timezone, next_at,
                                       booking_key)
                select %s, thread_id, %s, requested_by, %s, %s, %s, %s from runs
                where id = %s and (select count(*) from schedules
                                   where thread_id = runs.thread_id and ended_at is null) < %s
                returning {SCHEDULE}
                """,
                (
                    uuid4(),
                    clean(task),
                    cron,
                    timezone,
                    next_at,
                    booking_key,
                    run_id,
                    MAX_PER_THREAD,
                ),
            )
            if booked := await cur.fetchone():
                return booked
            raise BadSchedule(f"This conversation already has {MAX_PER_THREAD} schedules.")

    async def active(self, run_id: UUID) -> list[Schedule]:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Schedule))
            await cur.execute(
                f"select {SCHEDULE} from schedules where ended_at is null and {IN_REACH} "
                "order by next_at",
                {"run": run_id},
            )
            return await cur.fetchall()

    async def cancel(self, run_id: UUID, schedule_id: UUID) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "update schedules set ended_at = now() "
                f"where id = %(id)s and ended_at is null and {IN_REACH}",
                {"id": schedule_id, "run": run_id},
            )
            return cur.rowcount == 1

    async def fire_due(self) -> bool:
        """Turn one due schedule into a run. Says whether there was one."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=class_row(Schedule))
            await cur.execute(
                f"select {SCHEDULE} from schedules where ended_at is null and next_at <= now() "
                "order by next_at limit 1 for update skip locked"
            )
            due = await cur.fetchone()
            if due is None:
                return False
            # If the last run is not over, perhaps waiting for approval, skip this turn.
            busy = await conn.execute(
                "select 1 from runs where schedule_id = %s and finished_at is null limit 1",
                (due.id,),
            )
            if await busy.fetchone() is None:
                await insert_run(
                    conn,
                    due.thread_id,
                    f"Scheduled task, booked earlier in this conversation:\n{due.task}",
                    f"schedule:{due.id}:{due.next_at.isoformat()}",
                    due.requested_by,
                    due.id,
                )
            if due.cron:
                # Counting from now means turns missed while the server was down run once.
                next_at = next_time(due.cron, due.timezone, datetime.now(UTC))
                await conn.execute(
                    "update schedules set next_at = %s where id = %s", (next_at, due.id)
                )
            else:
                await conn.execute("update schedules set ended_at = now() where id = %s", (due.id,))
            return True


def schedule_tools(schedules: Schedules) -> list[BaseTool]:
    @tool
    async def schedule_task(
        task: str,
        runtime: ToolRuntime,
        in_minutes: int | None = None,
        at: str | None = None,
        cron: str | None = None,
        timezone: str | None = None,
    ) -> str:
        """Book work to do later in this conversation, once or on repeat.

        Give exactly one of in_minutes, at and cron. For a time of day, use at and never work out
        the minutes yourself. For "tomorrow" or a weekday, call current_time first. Tell the person
        the day and time that this tool returns, and not the one you had in mind.

        Args:
            task: What to do then, written so that it makes sense on its own.
            in_minutes: Run once, this many minutes from now. Only for "in 20 minutes" and the like.
            at: Run once, at this date and time in the timezone below, such as 2027-01-31 09:00.
            cron: Run on repeat: a five-field cron expression, at most once an hour.
            timezone: IANA timezone of at or cron, such as Asia/Kolkata. The person's own, unless
                they name another.
        """
        run_id = current_run_id(runtime)
        try:
            booked = await schedules.book(
                run_id, f"{run_id}:{runtime.tool_call_id}", task, in_minutes, cron, timezone, at
            )
        except BadSchedule as error:
            return f"Not booked: {error}"
        zone = ZoneInfo(booked.timezone)
        clock = datetime.now(UTC).astimezone(zone).strftime(SHOWN_TIME)
        return (
            f"Booked. {booked.describe()}\nIt is {clock} there now. If that is not the time they "
            "asked for, cancel it and book again before you answer."
        )

    @tool
    async def list_schedules(runtime: ToolRuntime) -> str:
        """List the work booked in this conversation, or in all of a person's direct messages."""
        active = await schedules.active(current_run_id(runtime))
        return "\n".join(schedule.describe() for schedule in active) or "Nothing is booked."

    @tool
    async def cancel_schedule(schedule_id: str, runtime: ToolRuntime) -> str:
        """Cancel booked work, by the id that list_schedules shows."""
        try:
            cancelled = await schedules.cancel(current_run_id(runtime), UUID(schedule_id))
        except ValueError:
            cancelled = False
        return "Cancelled." if cancelled else "No such schedule here."

    return [schedule_task, list_schedules, cancel_schedule]
