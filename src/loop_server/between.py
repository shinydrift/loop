"""What agents ask each other, for the web application.

loop is the only one that asks: it picks an agent, passes a question on and gets an answer. An admin
sees all of it, and everyone else what was asked for them.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from psycopg_pool import AsyncConnectionPool

from loop_server.health import WORKED
from loop_server.traces import AGENT, NAME, SECONDS, Clock, without_sender, worked
from loop_server.visits import Visitor

DAYS = 7
PAGE = 25
OUTCOMES = {"succeeded": "Done", "failed": "Failed", "stopped": "Stopped"}

_ASKED = f"""
    select r.id, r.seq, r.asked_by, p.thread_id, r.requested_by as person, r.created_at,
           r.finished_at, r.status, r.message, r.output, r.error, {NAME.format("r")} as agent,
           {NAME.format("p")} as asker,
           r.finished_at is null and exists (select 1 from actions w where w.run_id = r.id
                                             and w.status = 'pending') as waits
    from runs r join runs p on p.id = r.asked_by
         {AGENT.format("r", "v", "a")} {AGENT.format("p", "pv", "pa")}
    where r.asked_by is not null and (%(is_admin)s or r.requested_by = %(person)s)
      and (%(agent)s::text is null or {NAME.format("r")} = %(agent)s)
"""
# The second agent is named by its own table.
_ASKED = _ASKED.replace("coalesce(a.name, case p.", "coalesce(pa.name, case p.")


@dataclass(frozen=True)
class Pair:
    asker: str
    agent: str
    times: int
    failed: int
    typical: float | None
    cost: float


@dataclass(frozen=True)
class Asked:
    seq: int
    asker: str
    agent: str
    person: str | None
    at: datetime
    outcome: str
    question: str
    answer: str
    seconds: float
    cost: float
    # Where it happened: the conversation, and the message that led to it.
    thread_id: UUID
    turn: UUID


class Between:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def look(
        self, visitor: Visitor, agent: str | None = None, before: int | None = None
    ) -> tuple[list[Pair], list[Asked], int | None]:
        """The pairs of the last days, the newest questions, and where the next page begins."""
        who = {"is_admin": visitor.is_admin, "person": visitor.person, "agent": agent}
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(f"set local statement_timeout = '{SECONDS}s'")
            cur = await conn.execute(
                f"""
                with shown as materialized (
                    {_ASKED} and r.created_at > now() - make_interval(days => {DAYS})
                ), worked as ({WORKED}), spent as (
                    select e.run_id, sum(e.cost_usd) as cost
                    from run_events e join shown on shown.id = e.run_id group by e.run_id
                )
                select asker, agent, count(*) as times,
                       count(*) filter (where status = 'failed') as failed,
                       percentile_cont(0.5) within group (order by seconds)::float as typical,
                       coalesce(sum(cost), 0)::float as cost
                from shown left join worked on worked.run_id = shown.id
                     left join spent on spent.run_id = shown.id
                group by asker, agent order by times desc, agent
                """,
                who,
            )
            pairs = [Pair(**row) for row in await cur.fetchall()]
            cur = await conn.execute(
                f"{_ASKED} and (%(before)s::bigint is null or r.seq < %(before)s) "
                f"order by r.seq desc limit {PAGE + 1}",
                {**who, "before": before},
            )
            rows = await cur.fetchall()
            more = rows[PAGE - 1]["seq"] if len(rows) > PAGE else None
            rows = rows[:PAGE]
            cur = await conn.execute(
                "select run_id, kind, created_at, cost_usd from run_events "
                "where run_id = any(%s) order by id",
                ([row["id"] for row in rows],),
            )
            events: dict[UUID, list[dict[str, Any]]] = {row["id"]: [] for row in rows}
            for event in await cur.fetchall():
                events[event["run_id"]].append(event)
        return pairs, [_asked(row, events[row["id"]]) for row in rows], more


def _asked(row: dict[str, Any], events: list[dict[str, Any]]) -> Asked:
    now = None if row["finished_at"] else datetime.now(UTC)
    outcome = "Waiting for a yes" if row["waits"] else OUTCOMES.get(row["status"], "In progress")
    answer = row["output"] or row["error"]
    if not answer:
        answer = "None yet" if now else "None"
    return Asked(
        seq=row["seq"],
        asker=row["asker"],
        agent=row["agent"],
        person=row["person"],
        at=row["created_at"],
        outcome=outcome,
        question=without_sender(row["message"]) or "Deleted, as it is old",
        answer=answer if row["message"] else "Deleted, as it is old",
        seconds=Clock(worked(events, now)).total,
        cost=sum(float(event["cost_usd"] or 0) for event in events),
        thread_id=row["thread_id"],
        turn=row["asked_by"],
    )
