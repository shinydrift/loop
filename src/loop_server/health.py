"""How loop and its agents are doing, in numbers, for the web application.

A run is one message, email, pull request or booked job, and also what loop passed on to another
agent. An admin sees all of them, and what loop does for itself as one line. Everyone else sees what
was done for them. Days are those of the daily limit, so they begin at midnight UTC.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from math import ceil, log10
from typing import Any
from uuid import UUID

from psycopg_pool import AsyncConnectionPool

from loop_server.config import Settings
from loop_server.db import RunQueue
from loop_server.goals import Goals
from loop_server.health_limits import Limits
from loop_server.memory import UPKEEP
from loop_server.standing import MISSED, Standing
from loop_server.traces import SECONDS, WORKED, tool_name
from loop_server.visits import Visitor

RANGES = {1: "Today", 7: "Last 7 days", 30: "Last 30 days"}
ITS_UPKEEP = "loop's upkeep"
# What still fails is looked for this far back.
LOOK_BACK_DAYS = 7
# A run that nothing holds up starts within seconds.
STUCK_MINUTES = 5
SLOW_TOOL_SECONDS = 10
MAX_WAITS = 5
MAX_TOOLS = 10
NEAR_LIMIT = 0.8

_IS_UPKEEP = "(r.purpose is not null or r.agent = any(%(upkeep)s))"
_RUNS = f"""
    select id, seq, thread_id, asked_by, status, error, requested_by, created_at, finished_at,
           available_at, is_upkeep, agent_shown from (
        select r.id, r.seq, r.thread_id, r.asked_by, r.status, r.error, r.requested_by,
               r.created_at, r.finished_at, r.available_at, {_IS_UPKEEP} as is_upkeep,
               case when {_IS_UPKEEP} then %(its_upkeep)s
                    else coalesce(a.name, case r.agent when 'assistant' then 'loop'
                                          else r.agent end) end as agent_shown
        from runs r left join custom_agent_versions v on r.agent = 'custom:' || v.id
                    left join custom_agents a on a.id = v.agent_id
        where %(is_admin)s or r.requested_by = %(person)s and not {_IS_UPKEEP}
    ) r where %(agent)s::text is null or r.agent_shown = %(agent)s
"""


@dataclass(frozen=True)
class Alert:
    kind: str  # Failed, or Waiting
    title: str
    agent: str
    text: str
    link: str = ""
    leads_to: str = "conversation"


@dataclass
class Day:
    date: date
    done: int = 0
    failed: int = 0
    other: int = 0
    cost: float = 0

    @property
    def runs(self) -> int:
        return self.done + self.failed + self.other


@dataclass
class AgentRow:
    name: str
    runs: int = 0
    failed: int = 0
    typical: float | None = None
    slow: float | None = None
    cost: float = 0


@dataclass(frozen=True)
class ToolRow:
    name: str
    agent: str
    runs: int
    failed: int
    typical: float | None
    problem: str
    at: datetime | None


@dataclass(frozen=True)
class Health:
    alerts: list[Alert]
    days: list[Day]
    agents: list[AgentRow]
    tools: list[ToolRow]
    waiting: int
    longest_wait: float
    # None unless everything that counts towards it is shown.
    day_limit: float | None
    # What people set for the agents that this visitor may change.
    limits: list[Standing]

    @property
    def runs(self) -> int:
        return sum(day.runs for day in self.days)

    @property
    def failed(self) -> int:
        return sum(day.failed for day in self.days)

    @property
    def cost(self) -> float:
        return sum(day.cost for day in self.days)

    @property
    def most_runs(self) -> int:
        return max(2, round(nice(max(day.runs for day in self.days))))

    @property
    def most_cost(self) -> float:
        most = max(day.cost for day in self.days)
        return nice(max(most, self.day_limit * 1.1) if self.draws_limit else most)

    @property
    def draws_limit(self) -> bool:
        """Not if it is so far up that the days would look alike."""
        return bool(self.day_limit) and max(day.cost for day in self.days) > self.day_limit / 5


def nice(number: float) -> float:
    """The next number up that is good to read at the top of a chart."""
    if number <= 0:
        return 1
    unit = 10 ** (ceil(log10(number)) - 1)
    return next(
        round(step * unit, 6)
        for step in (1, 1.2, 1.5, 2, 3, 4, 5, 6, 8, 10)
        if step * unit >= number
    )


class Watch:
    def __init__(self, pool: AsyncConnectionPool, settings: Settings) -> None:
        self.pool = pool
        self.settings = settings
        self.goals, self.limits = Goals(pool), Limits(pool)

    async def look(self, visitor: Visitor, days: int = 7, agent: str | None = None) -> Health:
        now = datetime.now(UTC)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        since = today - timedelta(days=days - 1)
        who = {
            "person": visitor.person,
            "is_admin": visitor.is_admin,
            "upkeep": list(UPKEEP),
            "its_upkeep": ITS_UPKEEP,
            "agent": agent,
            "since": since,
        }
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(f"set local statement_timeout = '{SECONDS}s'")
            by_day, by_agent = await self._runs(conn, who, since, days)
            tools = await self._tools(conn, who)
            waits = await self._waits(conn, who)
            alerts = [
                *await self._failing(conn, who, now, visitor),
                *await self._troubles(conn, who),
                *await self._stuck(conn, who),
                *(self._waiting(row, now) for row in waits[:MAX_WAITS]),
            ]
            spending = await RunQueue(self.pool).limits(conn)
        alerts += [
            Alert(
                *("Failed", "Goal missed", one.agent, f"{one.title}. {one.note}."),
                *(f"/goals/{one.id}", "goal"),
            )
            for one in await self.goals.look(visitor.person)
            if one.state == MISSED and agent in (None, one.agent)
        ]
        limits = [
            one for one in await self.limits.look(visitor.person) if agent in (None, one.agent)
        ]
        alerts += [
            Alert("Failed", "Past its limit", one.agent, f"{one.title}. Now {one.now}. {one.note}.")
            for one in limits
            if one.state == MISSED
        ]
        day_limit = None
        if visitor.is_admin and not agent:
            day_limit = float(spending.get("max_day_usd", self.settings.max_day_usd))
            if by_day[-1].cost >= day_limit * NEAR_LIMIT:
                text = (
                    f"${by_day[-1].cost:.2f} of today's ${day_limit:.2f} is spent. At the limit, "
                )
                text += "everything waits until midnight UTC."
                alerts.insert(0, Alert("Waiting", "Near the limit", "loop", text))
        return Health(
            alerts=alerts,
            days=by_day,
            agents=by_agent,
            tools=tools,
            waiting=len(waits),
            longest_wait=(now - waits[0]["created_at"]).total_seconds() if waits else 0,
            day_limit=day_limit,
            limits=limits,
        )

    async def _runs(
        self, conn, who: dict[str, Any], since: datetime, days: int
    ) -> tuple[list[Day], list[AgentRow]]:
        by_day = {
            day.date: day for day in (Day(since.date() + timedelta(days=i)) for i in range(days))
        }
        by_agent: dict[str, AgentRow] = {}
        cur = await conn.execute(
            f"""
            with shown as ({_RUNS})
            select agent_shown as agent, (created_at at time zone 'UTC')::date as day,
                   count(*) as runs, count(*) filter (where status = 'succeeded') as done,
                   count(*) filter (where status = 'failed') as failed
            from shown where created_at >= %(since)s group by 1, 2
            """,
            who,
        )
        for row in await cur.fetchall():
            line = by_agent.setdefault(row["agent"], AgentRow(row["agent"]))
            line.runs += row["runs"]
            line.failed += row["failed"]
            if day := by_day.get(row["day"]):
                day.done += row["done"]
                day.failed += row["failed"]
                day.other += row["runs"] - row["done"] - row["failed"]
        # By when it was spent, as the limit counts it.
        cur = await conn.execute(
            f"""
            with shown as ({_RUNS})
            select s.agent_shown as agent, (e.created_at at time zone 'UTC')::date as day,
                   sum(e.cost_usd) as cost
            from run_events e join shown s on s.id = e.run_id
            where e.cost_usd is not null and e.created_at >= %(since)s group by 1, 2
            """,
            who,
        )
        for row in await cur.fetchall():
            cost = float(row["cost"])
            by_agent.setdefault(row["agent"], AgentRow(row["agent"])).cost += cost
            if day := by_day.get(row["day"]):
                day.cost += cost
        cur = await conn.execute(
            f"""
            with shown as materialized (
                select id, agent_shown, status from ({_RUNS}) found where created_at >= %(since)s
            ), took as ({WORKED})
            select s.agent_shown as agent,
                   percentile_cont(0.5) within group (order by took.seconds) as typical,
                   percentile_cont(0.95) within group (order by took.seconds) as slow
            from shown s join took on took.run_id = s.id group by 1
            """,
            who,
        )
        for row in await cur.fetchall():
            line = by_agent[row["agent"]]
            line.typical, line.slow = _seconds(row["typical"]), _seconds(row["slow"])
        rows = sorted(by_agent.values(), key=lambda row: (row.name == ITS_UPKEEP, -row.runs))
        return list(by_day.values()), rows

    async def _tools(self, conn, who: dict[str, Any]) -> list[ToolRow]:
        # Not what asks an agent, as it takes as long as the agent, and fails when that does.
        cur = await conn.execute(
            f"""
            with shown as materialized (
                select id, agent_shown from ({_RUNS}) found where created_at >= %(since)s
            ), ended as (
                select e.id, e.run_id, s.agent_shown as agent, e.created_at,
                       e.kind = 'tool_failed' as failed, e.detail->>'tool' as tool,
                       e.detail->>'call' as call,
                       left(coalesce(e.detail->>'error', e.detail->>'result'), 300) as said
                from run_events e join shown s on s.id = e.run_id
                where e.kind in ('tool_finished', 'tool_failed')
                  and e.detail->>'tool' <> 'ask_agent'
            ), begun as (
                -- The last, as a tool that was cut off by a crash begins again.
                select e.run_id, e.detail->>'call' as call, max(e.created_at) as at
                from run_events e join shown s on s.id = e.run_id
                where e.kind = 'tool_started' and e.detail->>'call' is not null group by 1, 2
            ), counted as (
                select tool, agent, count(*) as runs, count(*) filter (where failed) as failed,
                       percentile_cont(0.5) within group (
                           order by extract(epoch from ended.created_at - begun.at)) as typical,
                       (array_agg(said order by ended.id desc) filter (where failed))[1] as problem,
                       max(ended.created_at) filter (where failed) as at
                from ended left join begun using (run_id, call) group by 1, 2
            )
            select tool, agent, runs, failed, typical, problem, at from counted
            where failed > 0 or typical >= {SLOW_TOOL_SECONDS}
            order by failed desc, typical desc nulls last limit {MAX_TOOLS}
            """,
            who,
        )
        return [
            ToolRow(
                tool_name(row["tool"]),
                row["agent"],
                row["runs"],
                row["failed"],
                _seconds(row["typical"]),
                _short(row["problem"]),
                row["at"],
            )
            for row in await cur.fetchall()
        ]

    async def _failing(
        self, conn, who: dict[str, Any], now: datetime, visitor: Visitor
    ) -> list[Alert]:
        """Agents that did not succeed since they last failed. A single failure in between is not
        one to look at, as the numbers show it."""
        cur = await conn.execute(
            f"""
            with shown as materialized (
                select id, thread_id, asked_by, status, error, finished_at, is_upkeep, agent_shown
                from ({_RUNS}) found where finished_at >= %(back)s
            ), worked as (
                select agent_shown, max(finished_at) as at from shown
                where status = 'succeeded' group by 1
            )
            select s.agent_shown as agent, count(*) as times, max(s.finished_at) as at,
                   (array_agg(s.error order by s.finished_at desc))[1] as error,
                   (array_agg(coalesce(p.thread_id, s.thread_id) || '?run=' || coalesce(p.id, s.id)
                              order by s.finished_at desc))[1] as place,
                   bool_or(s.is_upkeep) as is_upkeep
            from shown s left join worked w using (agent_shown)
                         left join runs p on p.id = s.asked_by
            where s.status = 'failed' and s.finished_at > coalesce(w.at, '-infinity')
            group by 1 order by 3 desc
            """,
            {**who, "back": now - timedelta(days=LOOK_BACK_DAYS)},
        )
        found = []
        for row in await cur.fetchall():
            times = "" if row["times"] == 1 else f" {row['times']} times in a row"
            at = row["at"].astimezone(visitor.timezone)
            text = f"failed{times}, last on {at:%a %d %b at %H:%M}: {_short(row['error'])}"
            link = "" if row["is_upkeep"] else f"/conversations/{row['place']}"
            found.append(Alert("Failed", "Failed", row["agent"], text, link))
        return found

    async def _troubles(self, conn, who: dict[str, Any]) -> list[Alert]:
        """What keeps an agent from running by itself."""
        cur = await conn.execute(
            "select name, trouble from custom_agents where trouble is not null "
            "and removed_at is null and (%(is_admin)s or owner = %(person)s) "
            "and (%(agent)s::text is null or name = %(agent)s) order by name",
            who,
        )
        return [
            Alert("Failed", "Not working", row["name"], _short(row["trouble"]))
            for row in await cur.fetchall()
        ]

    async def _stuck(self, conn, who: dict[str, Any]) -> list[Alert]:
        """What should have begun by now, and what the daily limit stopped."""
        cur = await conn.execute(
            f"""
            with shown as ({_RUNS})
            select count(*) filter (where s.available_at > now()) as limited,
                   count(*) filter (where s.available_at < now() - make_interval(mins => %(stuck)s))
                       as stuck
            from shown s where s.finished_at is null and s.status = 'queued' and (
                s.available_at > now() and (
                    select kind from run_events where run_id = s.id order by id desc limit 1
                ) = 'limit_reached'
                -- In a conversation, each waits for the one before.
                or s.available_at <= now() and not exists (
                    select 1 from runs o where o.thread_id = s.thread_id and o.seq < s.seq
                    and o.finished_at is null))
            """,
            {**who, "stuck": STUCK_MINUTES},
        )
        row = await cur.fetchone()
        found = []
        if row["stuck"]:
            what = "1 run has" if row["stuck"] == 1 else f"{row['stuck']} runs have"
            text = f"{what} waited more than {STUCK_MINUTES} minutes to begin. The worker may be "
            text += "down, or busy with others."
            found.append(Alert("Failed", "Not begun", "loop", text))
        if row["limited"]:
            what = "1 run waits" if row["limited"] == 1 else f"{row['limited']} runs wait"
            text = f"{what} for tomorrow, as a spending limit is reached."
            found.append(Alert("Waiting", "Limit reached", "loop", text))
        return found

    async def _waits(self, conn, who: dict[str, Any]) -> list[dict[str, Any]]:
        """What waits for a yes, the oldest first."""
        cur = await conn.execute(
            f"""
            with shown as ({_RUNS})
            select w.tool, w.created_at, s.agent_shown as agent, s.requested_by,
                   coalesce(p.thread_id, s.thread_id) as thread
            from actions w join shown s on s.id = w.run_id left join runs p on p.id = s.asked_by
            where w.status = 'pending' and s.finished_at is null order by w.created_at
            """,
            who,
        )
        return await cur.fetchall()

    def _waiting(self, row: dict[str, Any], now: datetime) -> Alert:
        hours = (now - row["created_at"]).total_seconds() / 3600
        left = max(0, self.settings.approval_hours - hours)
        text = f"has waited {_hours(hours)} for {row['requested_by'] or 'an answer'}: "
        text += f"{tool_name(row['tool'])}. Without an answer it counts as a no in {_hours(left)}."
        thread: UUID = row["thread"]
        return Alert("Waiting", "Waiting for a yes", row["agent"], text, f"/conversations/{thread}")


def _seconds(value: Decimal | float | None) -> float | None:
    return None if value is None else float(value)


def _short(text: str | None) -> str:
    line = " ".join((text or "").split())
    return (line if len(line) <= 160 else f"{line[:160]}…") or "no reason is kept"


def _hours(hours: float) -> str:
    if hours < 1:
        minutes = max(1, round(hours * 60))
        return f"{minutes} minute{'s' * (minutes != 1)}"
    if hours < 48:
        return f"{round(hours)} hour{'s' * (round(hours) != 1)}"
    return f"{round(hours / 24)} days"
