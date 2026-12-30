"""Limits on what an agent may cost, how long it takes and the like, for the health page.

All of it is counted from what loop records anyway, whenever someone looks. Nothing is stopped by
these: whoever may change the agent sees on the health page that one is passed, and loop goes by it
when it looks for changes to suggest. See dreams.py.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from loop_server.custom import PREFIX, CustomAgents, Refused
from loop_server.db import columns
from loop_server.email import LITTLE_EDITING
from loop_server.standing import DAYS, MET, MISSED, NO_DATA, Standing, Subject, plain, subjects
from loop_server.traces import SECONDS, WORKED

# What each number is, to choose from, and what the limit is then called.
MEASURES = {
    "failed": ("Percent of runs that fail, at most", "At most {}% of runs fail"),
    "time": ("Seconds that a run typically takes, at most", "A run typically takes at most {} s"),
    "cost": ("Dollars spent in 7 days, at most", "Costs at most ${} in 7 days"),
    "runs": ("Runs in 7 days, at least", "At least {} runs in 7 days"),
    "drafts": (
        "Percent of drafts sent with little or no editing, at least (only for email)",
        "At least {}% of drafts are sent with little or no editing",
    ),
    "by": (
        "Time of day by which its answer is there, such as 09:15 (only on a schedule)",
        "Its answer is there by {}",
    ),
}
AT_MOST = ("failed", "time", "cost", "by")
# In place of the minutes, for a day on which there was no answer.
NEVER = 100_000
SHOWN = {"time": "{} s", "cost": "${}", "runs": "{}"}


@dataclass(frozen=True)
class Limit:
    id: UUID
    agent_id: UUID | None
    measure: str
    target: Decimal


class Limits:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool
        self.agents = CustomAgents(pool)

    async def subjects(self, person: str) -> list[Subject]:
        return await subjects(self.agents, person)

    async def put(self, person: str, name: str, measure: str, target: str) -> None:
        """Takes the place of an earlier one for the same. Raises Refused."""
        subject = next((one for one in await self.subjects(person) if one.name == name), None)
        if subject is None:
            raise Refused("There is no agent with that name that you may change.")
        if measure not in MEASURES:
            raise Refused("Choose what to count.")
        if measure == "drafts" and not subject.is_email:
            raise Refused("Only agents for email write drafts.")
        if measure == "by" and not subject.has_schedule:
            raise Refused("Only an agent that runs on a schedule has a time to answer by.")
        is_share = measure in ("failed", "drafts")
        number = _minutes(target) if measure == "by" else _number(target, is_share)
        async with self.pool.connection() as conn:
            await conn.execute(
                "insert into health_limits (id, agent_id, measure, target, set_by) "
                "values (%s, %s, %s, %s, %s) on conflict (agent_id, measure) do update "
                "set target = excluded.target, set_by = excluded.set_by, set_at = now()",
                (uuid4(), subject.id, measure, number, person),
            )

    async def remove(self, person: str, id: UUID) -> None:
        ids = [subject.id for subject in await self.subjects(person)]
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "delete from health_limits where id = %s "
                "and (agent_id = any(%s::uuid[]) or agent_id is null and %s)",
                (id, [one for one in ids if one], None in ids),
            )
            if not cur.rowcount:
                raise Refused("There is no such limit that you may remove.")

    async def look(self, person: str) -> list[Standing]:
        """Those of the agents that this person may change, what is passed first."""
        names = {one.id: one.name for one in await self.subjects(person)}
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(f"set local statement_timeout = '{SECONDS}s'")
            cur = conn.cursor(row_factory=class_row(Limit))
            await cur.execute(f"select {columns(Limit)} from health_limits order by seq")
            limits = [one for one in await cur.fetchall() if one.agent_id in names]
            if not limits:
                return []
            counted = await self._counted(conn, {one.agent_id for one in limits})
        found = [
            _standing(one, names[one.agent_id], counted.get(one.agent_id, {})) for one in limits
        ]
        order = (MISSED, NO_DATA, MET)
        return sorted(found, key=lambda one: order.index(one.state))

    async def _counted(self, conn, agents: set[UUID | None]) -> dict[UUID | None, dict]:
        cur = await conn.execute(
            f"""
            with shown as materialized (
                select r.id, r.status, v.agent_id, r.post_to, r.finished_at,
                       -- Counted from the day it began, for one that ends after midnight.
                       extract(epoch from
                           coalesce(r.delivered_at, r.finished_at) at time zone v.timezone
                           - date_trunc('day', r.created_at at time zone v.timezone)) / 60
                           as minutes
                from runs r left join custom_agent_versions v on r.agent = '{PREFIX}' || v.id
                where r.created_at > now() - make_interval(days => {DAYS}) and r.purpose is null
                  and (r.agent = 'assistant' and %(itself)s or v.agent_id = any(%(agents)s))
            ), worked as ({WORKED}), spent as (
                select e.run_id, sum(e.cost_usd) as cost
                from run_events e join shown on shown.id = e.run_id group by e.run_id
            )
            select s.agent_id, count(*) as runs,
                   count(*) filter (where s.status = 'succeeded') as done,
                   count(*) filter (where s.status = 'failed') as failed,
                   percentile_cont(0.5) within group (order by w.seconds)::float as time,
                   coalesce(sum(p.cost), 0)::float as cost,
                   count(*) filter (where s.post_to is not null
                                      and s.finished_at is not null) as booked,
                   count(*) filter (where s.post_to is not null and s.finished_at is not null
                                      and s.status <> 'succeeded') as missing,
                   max(s.minutes) filter (where s.post_to is not null
                                            and s.status = 'succeeded')::float as latest,
                   count(m.sent_match) as sent,
                   count(*) filter (where m.sent_match >= %(little)s) as kept
            from shown s left join worked w on w.run_id = s.id left join spent p on p.run_id = s.id
                         left join emails m on m.run_id = s.id
            group by s.agent_id
            """,
            {
                "itself": None in agents,
                "agents": [one for one in agents if one],
                "little": LITTLE_EDITING,
            },
        )
        return {row["agent_id"]: row for row in await cur.fetchall()}


def _standing(limit: Limit, agent: str, row: dict) -> Standing:
    now, note = _count(limit.measure, row)
    state = NO_DATA
    if now is not None:
        target = float(limit.target)
        kept = now <= target if limit.measure in AT_MOST else now >= target
        state = MET if kept else MISSED
    target = _shown(limit.measure, limit.target)
    in_title = target if limit.measure == "by" else plain(limit.target)
    return Standing(
        id=limit.id,
        agent_id=limit.agent_id,
        agent=agent,
        title=MEASURES[limit.measure][1].format(in_title),
        target=target,
        now="" if now is None else _shown(limit.measure, now),
        state=state,
        note=note,
    )


def _count(measure: str, row: dict) -> tuple[float | None, str]:
    runs = row.get("runs", 0)
    note = f"{runs:,} run{'s' * (runs != 1)} in {DAYS} days"
    if measure == "runs":
        return runs, note
    if not runs:
        return None, "No runs in the last 7 days"
    if measure == "failed":
        over = row["done"] + row["failed"]
        note = f"{row['failed']} of {over} run{'s' * (over != 1)} failed in {DAYS} days"
        return (row["failed"] / over * 100 if over else None), note
    if measure == "by":
        booked, missing = row["booked"], row["missing"]
        if not booked:
            return None, "No answer was due in the last 7 days"
        note = f"{booked} answer{'s' * (booked != 1)} in {DAYS} days, and this was the latest"
        if missing:
            return NEVER, f"{missing} of {booked} answers never came"
        return row["latest"], note
    if measure == "drafts":
        if not row["sent"]:
            return None, "No draft was sent in the last 7 days"
        return row["kept"] / row["sent"] * 100, f"{row['kept']} of {row['sent']} sent drafts"
    return row[measure], note


def _number(text: str, is_share: bool) -> Decimal:
    try:
        number = Decimal(text.strip().rstrip("%").lstrip("$").replace(",", "."))
    except InvalidOperation:
        raise Refused("Give the target as a number.") from None
    if not number.is_finite() or not 0 <= number <= (100 if is_share else 1_000_000):
        raise Refused(f"The target is from 0 to {'100' if is_share else 'a million'}.")
    return round(number, 2)


def _minutes(text: str) -> Decimal:
    found = re.fullmatch(r"([01]?\d|2[0-3])[:.]([0-5]\d)", text.strip())
    if not found:
        raise Refused("Give the target as a time of day, such as 09:15.")
    return Decimal(int(found[1]) * 60 + int(found[2]))


def _shown(measure: str, number: Decimal | float) -> str:
    if measure == "cost":
        return f"${number:,.2f}"
    if measure == "by":
        days, minutes = divmod(int(number), 1_440)
        if number == NEVER:
            return "No answer"
        later = {0: "", 1: " the next day"}.get(days, f", {days} days later")
        return f"{minutes // 60:02}:{minutes % 60:02}{later}"
    return SHOWN.get(measure, "{}%").format(plain(round(number, 1)))
