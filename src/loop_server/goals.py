"""What agents are meant to achieve, and whether they do.

A goal is one sentence that should be true of each answer. It stands by itself, and any number of
agents can have it. It counts in two places. The tests of an agent look up its goals, see evals.py.
And once a week, a model reads some of the agent's real answers and says for each whether it does
what the goal says. That model has a single tool, which writes down its verdicts, so nothing that it
reads can make it do anything else.

Goals are for those who may change an agent. What the model says about single answers is only for
admins, as it can tell what other people asked. A missed goal shows on the health page, and is among
what loop goes by when it looks for changes to suggest. See dreams.py.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from uuid import UUID, uuid4

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from loop_server.custom import PREFIX, CustomAgents, Refused
from loop_server.db import clean, columns
from loop_server.guard import Access, current_run_id
from loop_server.knowledge import one_line
from loop_server.memory import GOAL_CHECKER, start_upkeep
from loop_server.standing import DAYS, MET, MISSED, NO_DATA, Miss, Standing, Subject, subjects
from loop_server.traces import SECONDS, texts

INSTRUCTIONS = (files("loop_server") / "goals.md").read_text()
ACCESS = {"record_verdicts": Access.ALLOW}
# Marks the run, so that nobody finds it among their own conversations. It holds those of others.
PURPOSE = "goals"

MOST_READ = 20
# Of one agent.
MOST_GOALS = 10
MAX_TEXT = 300
MAX_REASON = 300
# About 25,000 tokens in all.
MAX_MESSAGE = 3_000
MAX_ALL = 100_000
# Of the answers that a goal applies to. Below that, it is missed. Not all of them, as the model can
# be wrong about one.
ENOUGH = 90
# Somebody who changes a goal may not be done yet, and each reading costs money.
SETTLES_MINUTES = 10


@dataclass(frozen=True)
class Goal:
    id: UUID
    text: str
    made_by: str
    changed_at: datetime | None


@dataclass(frozen=True)
class Shown:
    """A goal as one person sees it."""

    goal: Goal
    # Those that have it, of the ones that this person may change.
    agents: tuple[Subject, ...]
    # How many others have it.
    others: int
    may_change: bool


class Goals:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool
        self.agents = CustomAgents(pool)

    async def subjects(self, person: str) -> list[Subject]:
        """Those that this person may set goals for."""
        return await subjects(self.agents, person)

    async def seen(self, person: str) -> list[Shown]:
        """All goals that this person can use, in the order in which they were made.

        That is what they made, and what agents have that are not somebody's own for email: such a
        goal can tell what is in that inbox."""
        mine = {one.id: one for one in await self.subjects(person)}
        if not mine:
            return []
        role = await self.agents.roles.of(person)
        everyone = await self.agents.all()
        shared = {one.id for one in everyone if not one.watches_inbox} | {None}
        there = {one.id for one in everyone} | {None}
        found = []
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Goal))
            await cur.execute(
                f"select {columns(Goal)} from goals where removed_at is null order by seq"
            )
            goals = await cur.fetchall()
            having: dict[UUID, list[UUID | None]] = {}
            cur = await conn.execute("select goal_id, agent_id from agent_goals")
            for row in await cur.fetchall():
                if row["agent_id"] in there:
                    having.setdefault(row["goal_id"], []).append(row["agent_id"])
        for goal in goals:
            has = having.get(goal.id, [])
            is_shared = role != "member" and any(id in shared for id in has)
            if goal.made_by != person and not is_shared and not any(id in mine for id in has):
                continue
            others = [id for id in has if id not in mine]
            found.append(
                Shown(
                    goal,
                    tuple(one for id, one in mine.items() if id in has),
                    len(others),
                    # What they change counts for all agents that have it.
                    role == "admin" or goal.made_by == person or bool(has) and not others,
                )
            )
        return found

    async def of(self, agent: UUID | None) -> list[Goal]:
        """The goals of one agent, for its tests."""
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Goal))
            await cur.execute(
                f"select {columns(Goal, 'g.')} from goals g join agent_goals a on a.goal_id = g.id "
                "where g.removed_at is null and a.agent_id is not distinct from %s order by g.seq",
                (agent,),
            )
            return await cur.fetchall()

    async def add(self, person: str, text: str, names: Collection[str] = ()) -> UUID:
        """A goal for the agents with these names. One with the same words is used again. Raises
        Refused."""
        text = _checked_text(text)
        may = {one.name: one for one in await self.subjects(person)}
        if not may:
            raise Refused("Goals are set by those who may change an agent.")
        if set(names) - set(may):
            raise Refused("There is no agent with that name that you may change.")
        same = next((one.goal.id for one in await self.seen(person) if one.goal.text == text), None)
        id = same or uuid4()
        async with self.pool.connection() as conn, conn.transaction():
            if same is None:
                await conn.execute(
                    "insert into goals (id, text, made_by) values (%s, %s, %s)", (id, text, person)
                )
            await _give(conn, person, [(id, may[name].id) for name in names])
        return id

    async def change(self, person: str, id: UUID, text: str) -> None:
        """Counts for all agents that have it. Raises Refused."""
        await self._changeable(person, id)
        text = _checked_text(text)
        async with self.pool.connection() as conn:
            await conn.execute(
                "update goals set text = %s, changed_at = now() where id = %s and text <> %s",
                (text, id, text),
            )

    async def remove(self, person: str, id: UUID) -> None:
        await self._changeable(person, id)
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("update goals set removed_at = now() where id = %s", (id,))
            await conn.execute("delete from agent_goals where goal_id = %s", (id,))

    async def _changeable(self, person: str, id: UUID) -> None:
        if not any(one.goal.id == id and one.may_change for one in await self.seen(person)):
            raise Refused("There is no such goal that you may change.")

    async def give_to(
        self, person: str, id: UUID, names: Collection[str], shown: Collection[str]
    ) -> None:
        """Say which agents have a goal.

        shown: those that were there to choose from. Others stay as they are, as somebody may have
        made one in the meantime."""
        may = {one.name: one.id for one in await self.subjects(person)}
        if not {*names, *shown} <= set(may):
            raise Refused("There is no agent with that name that you may change.")
        await self._choose(
            person,
            [(id, may[name]) for name in names],
            [(id, may[name]) for name in shown if name not in names],
        )

    async def choose_for(
        self, person: str, agent: UUID | None, on: Collection[UUID], shown: Collection[UUID]
    ) -> None:
        """Say which goals an agent has. shown: as above."""
        if agent not in [one.id for one in await self.subjects(person)]:
            raise Refused("There is no such agent that you may change.")
        await self._choose(
            person, [(id, agent) for id in on], [(id, agent) for id in shown if id not in on]
        )

    async def _choose(
        self,
        person: str,
        on: Sequence[tuple[UUID, UUID | None]],
        off: Sequence[tuple[UUID, UUID | None]],
    ) -> None:
        known = {one.goal.id for one in await self.seen(person)}
        if not {id for id, _ in (*on, *off)} <= known:
            raise Refused("There is no such goal any more. Load the page again.")
        async with self.pool.connection() as conn, conn.transaction():
            for goal, agent in off:
                await conn.execute(
                    "delete from agent_goals where goal_id = %s "
                    "and agent_id is not distinct from %s",
                    (goal, agent),
                )
            await _give(conn, person, on)

    async def look(self, person: str) -> list[Standing]:
        """How the agents that this person may change do in real use, what is missed first."""
        mine = {one.id: one for one in await self.subjects(person)}
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(f"set local statement_timeout = '{SECONDS}s'")
            cur = await conn.execute(
                "select g.id, g.text, a.agent_id from goals g join agent_goals a "
                "on a.goal_id = g.id where g.removed_at is null order by g.seq, a.added_at"
            )
            goals = [row for row in await cur.fetchall() if row["agent_id"] in mine]
            if not goals:
                return []
            checked = await self._checked(conn, [row["id"] for row in goals], None in mine)
        found = [
            _read(row, mine[row["agent_id"]].name, checked.get((row["id"], row["agent_id"]), []))
            for row in goals
        ]
        order = (MISSED, NO_DATA, MET)
        return sorted(found, key=lambda one: order.index(one.state))

    async def _checked(
        self, conn: AsyncConnection, goals: list[UUID], with_reasons: bool
    ) -> dict[tuple[UUID, UUID | None], list[dict]]:
        """What the last reading for each goal and agent said, of the goal as it is now."""
        cur = await conn.execute(
            """
            with last as (
                select distinct on (c.goal_id, c.agent_id)
                       c.goal_id, c.agent_id, c.run_id, r.finished_at
                from goal_checks c join runs r on r.id = c.run_id join goals g on g.id = c.goal_id
                where c.goal_id = any(%s) and r.status = 'succeeded'
                  and r.created_at > coalesce(g.changed_at, '-infinity')
                order by c.goal_id, c.agent_id, r.seq desc
            )
            select l.goal_id, l.agent_id, l.finished_at, c.met, c.reason, a.outside_text,
                   coalesce(p.thread_id, a.thread_id) as thread_id, coalesce(p.id, a.id) as turn
            from last l join goal_checks c on (c.goal_id, c.run_id) = (l.goal_id, l.run_id)
                        join runs a on a.id = c.about left join runs p on p.id = a.asked_by
            order by c.number
            """,
            (goals,),
        )
        found: dict[tuple[UUID, UUID | None], list[dict]] = {}
        for row in await cur.fetchall():
            key = row["goal_id"], row["agent_id"]
            found.setdefault(key, []).append({**row, "is_shown": with_reasons})
        return found

    # Reading answers.

    async def queue_checks(self, only_for: str | None = None, now: datetime | None = None) -> int:
        """Have a model read some answers of each agent with a goal that was not read for a week.

        only_for: the one person that the model may work for, if it is somebody's own plan.
        """
        now = now or datetime.now(UTC)
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"""
                select l.added_by, l.agent_id, g.id, g.text
                from agent_goals l join goals g on g.id = l.goal_id
                    left join custom_agents a on a.id = l.agent_id
                where g.removed_at is null and a.removed_at is null
                  and (%(only)s::text is null or l.added_by = %(only)s)
                  and coalesce(g.changed_at, '-infinity')
                      <= %(now)s - interval '{SETTLES_MINUTES} minutes'
                  and not exists (
                      select 1 from goal_checks c join runs r on r.id = c.run_id
                      where c.goal_id = g.id and c.agent_id is not distinct from l.agent_id
                        and r.created_at > coalesce(g.changed_at, '-infinity')
                        and r.created_at > %(now)s - case
                          -- One that failed is made up for the next day.
                          when r.status = 'succeeded' then interval '7 days'
                          else interval '1 day' end)
                order by g.seq
                """,
                {"only": only_for, "now": now},
            )
            due: dict[tuple[str, UUID | None], list[dict]] = {}
            for row in await cur.fetchall():
                due.setdefault((row["added_by"], row["agent_id"]), []).append(row)
        queued = 0
        for (person, agent), goals in due.items():
            # They may have lost their role since, or the agent.
            if agent in [subject.id for subject in await self.subjects(person)]:
                queued += await self._queue_check(person, agent, goals, now)
        return queued

    async def _queue_check(
        self, person: str, agent: UUID | None, goals: Sequence[dict], now: datetime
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
            listed = "\n".join(f"{i}. {goal['text']}" for i, goal in enumerate(goals, 1))
            message = "\n\n".join([f"The goals:\n{listed}", *parts])
            # So that a goal that is changed again and again is read once a day at most.
            key = f"goals:{goals[0]['id']}:{agent or 'loop'}:{now.date()}"
            run = await start_upkeep(conn, GOAL_CHECKER, person, message, key)
            if run is None:
                return False
            await conn.execute("update runs set purpose = %s where id = %s", (PURPOSE, run.id))
            for number, goal in enumerate(goals, 1):
                for place, id in enumerate(about, 1):
                    await conn.execute(
                        "insert into goal_checks (run_id, goal_id, agent_id, goal, number, about) "
                        "values (%s, %s, %s, %s, %s, %s)",
                        (run.id, goal["id"], agent, number, place, id),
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


async def _give(conn: AsyncConnection, person: str, on: Sequence[tuple[UUID, UUID | None]]) -> None:
    # One at a time, for the count.
    await conn.execute("select pg_advisory_xact_lock(hashtextextended('goals', 0))")
    for goal, agent in on:
        await conn.execute(
            "insert into agent_goals (goal_id, agent_id, added_by) values (%s, %s, %s) "
            "on conflict do nothing",
            (goal, agent, person),
        )
    for agent in {agent for _, agent in on}:
        cur = await conn.execute(
            "select count(*) as n from agent_goals where agent_id is not distinct from %s", (agent,)
        )
        if (await cur.fetchone())["n"] > MOST_GOALS:
            raise Refused(f"An agent has at most {MOST_GOALS} goals. Take one off first.")


def _checked_text(text: str) -> str:
    text = one_line(clean(text))
    if not 1 <= len(text) <= MAX_TEXT:
        raise Refused(f"Say in 1 to {MAX_TEXT} characters what should be true of each answer.")
    return text


def _read(goal: dict, agent: str, rows: list[dict]) -> Standing:
    about = {"id": goal["id"], "agent_id": goal["agent_id"], "agent": agent, "title": goal["text"]}
    about["target"] = f"{ENOUGH}%"
    if not rows:
        return Standing(**about, now="", state=NO_DATA, note="Not read yet")
    read_at = rows[0]["finished_at"]
    met = sum(row["met"] is True for row in rows)
    applied = sum(row["met"] is not None for row in rows)
    if not applied:
        note = f"It applied to none of {len(rows)} answers"
        return Standing(**about, now="", state=NO_DATA, note=note, read_at=read_at)
    note = f"{met} of {applied} answers"
    if applied < len(rows):
        note += f", {len(rows) - applied} more did not apply"
    misses = tuple(
        Miss(row["reason"], row["thread_id"], row["turn"], row["outside_text"])
        for row in rows
        if row["met"] is False and row["is_shown"]
    )
    share = met / applied * 100
    state = MET if share >= ENOUGH else MISSED
    return Standing(
        **about, now=f"{share:.0f}%", state=state, note=note, read_at=read_at, misses=misses
    )


def _quoted(text: str) -> str:
    # A mark before each line, so that no message can pass for an answer.
    text = text if len(text) <= MAX_MESSAGE else f"{text[:MAX_MESSAGE]}… (cut off)"
    return "\n".join(f"> {line}" for line in text.splitlines()) or "> (nothing)"
