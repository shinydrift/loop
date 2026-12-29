"""What agents are meant to achieve, and whether they do.

A goal is checked in one of two ways. Most are counted from what loop records anyway, whenever
someone looks. For the others, a model reads some of the agent's answers once a week and says for
each whether it does what the goal says. That model has a single tool, which writes down its
verdicts, so nothing that it reads can make it do anything else.

Goals are for those who may change the agent. What the model says about single answers is only for
admins, as it can tell what other people asked. A missed goal shows on the health page, and is among
what loop goes by when it looks for changes to suggest. See dreams.py.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from importlib.resources import files
from uuid import UUID, uuid4

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from loop_server.custom import EMAIL, PREFIX, CustomAgents, Refused
from loop_server.db import clean, columns
from loop_server.email import LITTLE_EDITING
from loop_server.guard import Access, current_run_id
from loop_server.knowledge import one_line
from loop_server.memory import GOAL_CHECKER, start_upkeep
from loop_server.traces import ITSELF, SECONDS, WORKED, texts

INSTRUCTIONS = (files("loop_server") / "goals.md").read_text()
ACCESS = {"record_verdicts": Access.ALLOW}
# Marks the run, so that nobody finds it among their own conversations. It holds those of others.
PURPOSE = "goals"

DAYS = 7
MOST_READ = 20
MOST_GOALS = 10
MAX_TEXT = 300
MAX_REASON = 300
# About 25,000 tokens in all.
MAX_MESSAGE = 3_000
MAX_ALL = 100_000

READ = "read"
# What each number is, to choose from, and what the goal is then called.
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
class Goal:
    id: UUID
    agent_id: UUID | None
    measure: str
    text: str
    target: Decimal
    made_by: str
    created_at: datetime


@dataclass(frozen=True)
class Miss:
    """An answer that did not do what the goal says."""

    reason: str
    thread_id: UUID
    turn: UUID
    # Whether text from others is in it, so that the reason could be meant to steer someone.
    outside_text: bool


@dataclass(frozen=True)
class Standing:
    """A goal, and how the agent does against it."""

    goal: Goal
    agent: str
    # None if there is nothing to go by yet.
    now: float | None
    note: str
    read_at: datetime | None = None
    misses: tuple[Miss, ...] = ()

    @property
    def title(self) -> str:
        if self.goal.measure == READ:
            return self.goal.text
        target = self.target if self.goal.measure == "by" else plain(self.goal.target)
        return MEASURES[self.goal.measure][1].format(target)

    @property
    def target(self) -> str:
        return _shown(self.goal.measure, self.goal.target)

    @property
    def shown(self) -> str:
        return "" if self.now is None else _shown(self.goal.measure, self.now)

    @property
    def state(self) -> str:
        if self.now is None:
            return "No data yet"
        target = float(self.goal.target)
        met = self.now <= target if self.goal.measure in AT_MOST else self.now >= target
        return "Met" if met else "Missed"


@dataclass(frozen=True)
class Subject:
    """An agent that someone may set goals for. Without an id, it is loop itself."""

    id: UUID | None
    name: str
    is_email: bool = False
    has_schedule: bool = False


class Goals:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool
        self.agents = CustomAgents(pool)

    async def subjects(self, person: str) -> list[Subject]:
        """Those that this person may change."""
        role = await self.agents.roles.of(person)
        found = [Subject(None, ITSELF)] if role == "admin" else []
        for agent in await self.agents.all():
            # Whoever has an inbox connected needs no role for its agent.
            is_theirs = agent.owner == person and not agent.is_from_settings
            is_theirs = is_theirs and (agent.built_in == EMAIL or role != "member")
            if agent.is_shown_to(person) and (role == "admin" or is_theirs):
                found.append(
                    Subject(agent.id, agent.name, agent.built_in == EMAIL, bool(agent.cron))
                )
        return found

    async def add(self, person: str, name: str, measure: str, target: str, text: str = "") -> None:
        """Raises Refused."""
        subject = next((one for one in await self.subjects(person) if one.name == name), None)
        if subject is None:
            raise Refused("There is no agent with that name that you may change.")
        if measure not in (*MEASURES, READ):
            raise Refused("Choose what to count.")
        if measure == "drafts" and not subject.is_email:
            raise Refused("Only agents for email write drafts.")
        if measure == "by" and not subject.has_schedule:
            raise Refused("Only an agent that runs on a schedule has a time to answer by.")
        text = one_line(text) if measure == READ else ""
        if measure == READ and not 1 <= len(text) <= MAX_TEXT:
            raise Refused(f"Say in 1 to {MAX_TEXT} characters what should be true of each answer.")
        is_share = measure in ("failed", "drafts", READ)
        number = _minutes(target) if measure == "by" else _number(target, is_share)
        async with self.pool.connection() as conn, conn.transaction():
            # One at a time, for the count.
            await conn.execute("select pg_advisory_xact_lock(hashtextextended('goals', 0))")
            cur = await conn.execute(
                "select measure, text from goals where removed_at is null "
                "and agent_id is not distinct from %s",
                (subject.id,),
            )
            there = await cur.fetchall()
            if any((row["measure"], row["text"]) == (measure, text) for row in there):
                raise Refused("There is such a goal already. Remove it first to change its target.")
            if len(there) >= MOST_GOALS:
                raise Refused(f"An agent has at most {MOST_GOALS} goals. Remove one first.")
            await conn.execute(
                "insert into goals (id, agent_id, measure, text, target, made_by) "
                "values (%s, %s, %s, %s, %s, %s)",
                (uuid4(), subject.id, measure, text, number, person),
            )

    async def remove(self, person: str, id: UUID) -> None:
        ids = [subject.id for subject in await self.subjects(person)]
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "update goals set removed_at = now() where id = %s and removed_at is null "
                "and (agent_id = any(%s::uuid[]) or agent_id is null and %s)",
                (id, [one for one in ids if one], None in ids),
            )
            if not cur.rowcount:
                raise Refused("There is no such goal that you may remove.")

    async def look(self, person: str) -> list[Standing]:
        """The goals of the agents that this person may change, what is missed first."""
        subjects = {one.id: one for one in await self.subjects(person)}
        is_admin = None in subjects
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(f"set local statement_timeout = '{SECONDS}s'")
            cur = conn.cursor(row_factory=class_row(Goal))
            await cur.execute(
                f"select {columns(Goal)} from goals where removed_at is null order by seq"
            )
            goals = [goal for goal in await cur.fetchall() if goal.agent_id in subjects]
            if not goals:
                return []
            counted = await self._counted(conn, {goal.agent_id for goal in goals})
            checked = await self._checked(
                conn, [goal.id for goal in goals if goal.measure == READ], is_admin
            )
        found = []
        for goal in goals:
            name = subjects[goal.agent_id].name
            if goal.measure == READ:
                found.append(_read(goal, name, checked.get(goal.id, [])))
            else:
                now, note = _count(goal.measure, counted.get(goal.agent_id, {}))
                found.append(Standing(goal, name, now, note))
        order = ("Missed", "No data yet", "Met")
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

    async def _checked(self, conn, goals: list[UUID], with_reasons: bool) -> dict[UUID, list[dict]]:
        """What the last reading for each goal said."""
        cur = await conn.execute(
            """
            with last as (
                select distinct on (c.goal_id) c.goal_id, c.run_id, r.finished_at
                from goal_checks c join runs r on r.id = c.run_id
                where c.goal_id = any(%s) and r.status = 'succeeded'
                order by c.goal_id, r.seq desc
            )
            select l.goal_id, l.finished_at, c.met, c.reason, a.outside_text,
                   coalesce(p.thread_id, a.thread_id) as thread_id, coalesce(p.id, a.id) as turn
            from last l join goal_checks c on (c.goal_id, c.run_id) = (l.goal_id, l.run_id)
                        join runs a on a.id = c.about left join runs p on p.id = a.asked_by
            order by c.number
            """,
            (goals,),
        )
        found: dict[UUID, list[dict]] = {}
        for row in await cur.fetchall():
            found.setdefault(row["goal_id"], []).append({**row, "is_shown": with_reasons})
        return found

    # Reading answers.

    async def queue_checks(self, only_for: str | None = None, now: datetime | None = None) -> int:
        """Have a model read some answers of each agent with a goal that was not read for a week.

        only_for: the one person that the model may work for, if it is somebody's own plan.
        """
        now = now or datetime.now(UTC)
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Goal))
            await cur.execute(
                f"""
                select {columns(Goal, "g.")} from goals g
                    left join custom_agents a on a.id = g.agent_id
                where g.removed_at is null and a.removed_at is null and g.measure = '{READ}'
                  and (%(only)s::text is null or g.made_by = %(only)s)
                  and not exists (
                      select 1 from goal_checks c join runs r on r.id = c.run_id
                      where c.goal_id = g.id and r.created_at > %(now)s - case
                          -- One that failed is made up for the next day.
                          when r.status = 'succeeded' then interval '7 days'
                          else interval '1 day' end)
                order by g.seq
                """,
                {"only": only_for, "now": now},
            )
            due: dict[tuple[str, UUID | None], list[Goal]] = {}
            for goal in await cur.fetchall():
                due.setdefault((goal.made_by, goal.agent_id), []).append(goal)
        queued = 0
        for (person, agent), goals in due.items():
            # They may have lost their role since, or the agent.
            if agent in [subject.id for subject in await self.subjects(person)]:
                queued += await self._queue_check(person, agent, goals, now)
        return queued

    async def _queue_check(
        self, person: str, agent: UUID | None, goals: Sequence[Goal], now: datetime
    ) -> bool:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"""
                select r.id from runs r left join custom_agent_versions v
                                            on r.agent = '{PREFIX}' || v.id
                where r.status = 'succeeded' and r.purpose is null and r.message <> ''
                  and r.finished_at > %(now)s - make_interval(days => {DAYS})
                  and (v.agent_id = %(agent)s
                       or %(agent)s::uuid is null and r.agent = 'assistant')
                order by random() limit {MOST_READ}
                """,
                {"agent": agent, "now": now},
            )
            read = await texts(conn, [row["id"] for row in await cur.fetchall()])
            parts, about = [], []
            room = MAX_ALL
            for id, asked, answer in read:
                text = f"What came in:\n{_quoted(asked)}\nThe agent answered:\n{_quoted(answer)}"
                room -= len(text)
                if room < 0:
                    break
                about.append(id)
                parts.append(f"Conversation {len(about)}\n{text}")
            if not about:
                return False
            listed = "\n".join(f"{i}. {goal.text}" for i, goal in enumerate(goals, 1))
            message = "\n\n".join([f"The goals:\n{listed}", *parts])
            key = f"goals:{goals[0].id}:{now.date()}"
            run = await start_upkeep(conn, GOAL_CHECKER, person, message, key)
            if run is None:
                return False
            await conn.execute("update runs set purpose = %s where id = %s", (PURPOSE, run.id))
            for number, goal in enumerate(goals, 1):
                for place, id in enumerate(about, 1):
                    await conn.execute(
                        "insert into goal_checks (run_id, goal_id, goal, number, about) "
                        "values (%s, %s, %s, %s, %s)",
                        (run.id, goal.id, number, place, id),
                    )
            return True

    async def record(self, run_id: UUID, verdicts: Sequence["Verdict"]) -> list[tuple[int, int]]:
        """Write down what the model said. Returns the pairs of goal and conversation of which it
        said nothing yet."""
        async with self.pool.connection() as conn, conn.transaction():
            for one in verdicts:
                # A reason marks those that did not apply as looked at.
                reason = one_line(clean(one.reason))[:MAX_REASON]
                if one.met is None:
                    reason = reason or "It did not apply."
                await conn.execute(
                    "update goal_checks set met = %s, reason = %s "
                    "where run_id = %s and goal = %s and number = %s",
                    (one.met, reason, run_id, one.goal, one.conversation),
                )
            cur = await conn.execute(
                "select goal, number from goal_checks where run_id = %s and met is null "
                "and reason = '' order by goal, number",
                (run_id,),
            )
            return [(row["goal"], row["number"]) for row in await cur.fetchall()]


class Verdict(BaseModel):
    goal: int
    conversation: int
    met: bool | None = None
    reason: str = ""


def goal_tools(goals: Goals) -> list[BaseTool]:
    @tool
    async def record_verdicts(verdicts: list[Verdict], runtime: ToolRuntime) -> str:
        """Write down whether answers do what the goals say.

        Args:
            verdicts: For each goal and conversation, by their numbers: whether it is met, empty if
                the goal does not apply to it, and the reason in one short sentence.
        """
        left = await goals.record(current_run_id(runtime), verdicts)
        if not left:
            return "All recorded."
        listed = "; ".join(f"goal {goal}, conversation {number}" for goal, number in left)
        return f"Recorded. These are missing: {listed}"

    return [record_verdicts]


def in_words(missed: Sequence[Standing]) -> str:
    """Missed goals, for the model that looks for changes to suggest."""
    found = []
    for one in missed:
        found.append(
            f"- {one.agent}: {one.title} (target {one.target}, now {one.shown}; {one.note})"
        )
        # Nothing that a stranger could have written gets to a model that suggests changes.
        found += [f"  - {miss.reason}" for miss in one.misses if not miss.outside_text]
    return "\n".join(found)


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


def _read(goal: Goal, name: str, rows: list[dict]) -> Standing:
    if not rows:
        return Standing(goal, name, None, "Not read yet")
    met = sum(row["met"] is True for row in rows)
    applied = sum(row["met"] is not None for row in rows)
    note = f"{met} of {applied} answers"
    if applied < len(rows):
        note += f", {len(rows) - applied} more did not apply"
    misses = tuple(
        Miss(row["reason"], row["thread_id"], row["turn"], row["outside_text"])
        for row in rows
        if row["met"] is False and row["is_shown"]
    )
    now = met / applied * 100 if applied else None
    return Standing(goal, name, now, note, rows[0]["finished_at"], misses)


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


def plain(number: Decimal | float) -> str:
    """Without zeros at the end."""
    text = f"{number:,.2f}"
    return text.rstrip("0").rstrip(".")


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


def _quoted(text: str) -> str:
    # A mark before each line, so that no message can pass for an answer.
    text = text if len(text) <= MAX_MESSAGE else f"{text[:MAX_MESSAGE]}… (cut off)"
    return "\n".join(f"> {line}" for line in text.splitlines()) or "> (nothing)"


def since(standing: Standing, at: datetime | None, now: datetime) -> bool:
    """Whether a missed goal is news since a time: it was read again, or that is a week ago."""
    if at is None or at < now - timedelta(days=DAYS):
        return True
    return standing.read_at is not None and standing.read_at > at
