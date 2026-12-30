"""Keeps how the tests went, for the web application.

Those of loop itself are only for admins: a test can be made from a real email, and then its result
quotes that. Those of an agent are for whoever may change it.
"""

import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from loop_server.evals import NOW, Case, Costs, Result
from loop_server.traces import ITSELF

MOST_RUNS = 30
# The folder of cases made from real work, which Git ignores.
PRIVATE = "private/"
NAMES = {"assistant": ITSELF, "pull_requests": "pull-requests"}
# Such a run is not over yet.
GOING = ("waiting", "running")


@dataclass(frozen=True)
class EvalRun:
    id: UUID
    seq: int
    status: str
    model: str
    judge: str
    person: str | None
    cost_usd: float
    asked_at: datetime
    started_at: datetime | None
    asked_by: str | None
    agent_id: UUID | None
    problem: str | None
    stop_asked: bool
    # How many results there will be. 0 for one from the command line.
    planned: int
    results: int
    # The change that it compares with, if it does.
    candidate: dict[str, Any] | None
    # Those of the agent at that time, with "id" and "text". None for one from the command line.
    goals: list[dict[str, str]]
    # Of the cases that said something about the agent.
    passed: int
    cases: int
    void: int
    # The same with the change.
    changed_passed: int
    changed_cases: int

    @property
    def is_going(self) -> bool:
        return self.status in GOING


@dataclass(frozen=True)
class EvalResult:
    place: int
    name: str
    agent: str
    side: str
    outcome: str
    problems: list[str]
    # Each requirement, whether it was met, or None if it never came up, and why.
    verdicts: list[tuple[str, bool | None, str]]
    answer: str
    # What was said, with the fields of Shown. Empty for results from before this was kept.
    turns: list[dict[str, Any]]

    @property
    def met(self) -> int:
        return sum(met is True for _, met, _ in self.verdicts)


@dataclass(frozen=True)
class Last:
    """How a case went the last time that it said something about the agent."""

    passed: bool
    at: datetime
    run: UUID


def folder() -> Path:
    """Where the cases are, unless someone names another folder."""
    return Path(os.environ.get("LOOP_CONFIG_FILE", ".env")).parent / "evals"


_RUNS = """
    with cases as (
        select run_id, side, name, bool_and(outcome = 'passed')
                 filter (where outcome <> 'void') as passed, count(*) as results
        from eval_results group by run_id, side, name
    )
    select r.id, r.seq, r.status, r.model, r.judge, r.person, r.cost_usd::float, r.asked_at,
           r.started_at, r.asked_by, r.agent_id, r.problem, r.stop_asked, r.candidate, r.goals,
           (select count(*) from jsonb_object_keys(r.cases))
             * case when r.candidate is null then 1 else 2 end as planned,
           coalesce(sum(c.results), 0)::int as results,
           count(*) filter (where c.passed and c.side = 'now') as passed,
           count(c.passed) filter (where c.side = 'now') as cases,
           count(*) filter (where c.name is not null and c.passed is null) as void,
           count(*) filter (where c.passed and c.side = 'changed') as changed_passed,
           count(c.passed) filter (where c.side = 'changed') as changed_cases
    from eval_runs r left join cases c on c.run_id = r.id
"""


class Scores:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def keep(
        self,
        cases: Mapping[str, Case],
        results: Sequence[Result],
        costs: Costs,
        began: datetime,
        models: tuple[str, str, str],
    ) -> UUID:
        """A run from the command line. models: of the agents, of the judge and of the played
        people."""
        id, talks = uuid4(), any(case.conversation for case in cases.values())
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "insert into eval_runs (id, model, judge, person, cost_usd, started_at, "
                "asked_at, finished_at) values (%s, %s, %s, %s, %s, %s, %s, now())",
                (
                    *(id, models[0], models[1], models[2] if talks else None),
                    *(costs.total, began, began),
                ),
            )
            for place, one in enumerate(results):
                agent = cases[one.name].agent
                await add(conn, id, place, one, NAMES.get(agent, agent))
        return id

    async def runs(self, agent: UUID | None = None) -> list[EvalRun]:
        """Of this agent, or of loop itself. The newest first."""
        return await self._runs(
            "where r.agent_id is not distinct from %s group by r.id order by r.seq desc limit %s",
            (agent, MOST_RUNS),
        )

    async def run(self, id: UUID) -> EvalRun | None:
        found = await self._runs("where r.id = %s group by r.id", (id,))
        return found[0] if found else None

    async def _runs(self, query: str, values: tuple) -> list[EvalRun]:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(EvalRun))
            # A case that was repeated has passed if it did each time.
            await cur.execute(_RUNS + query, values)
            return await cur.fetchall()

    async def cases(self, run: UUID) -> dict[str, Case]:
        """The tests as they were when the run was asked for. None for one from the command line."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("select cases from eval_runs where id = %s", (run,))
            row = await cur.fetchone()
        return {name: Case.model_validate(body) for name, body in row["cases"].items()}

    async def results(self, run: UUID) -> list[EvalResult]:
        """What failed comes first."""
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(EvalResult))
            await cur.execute(
                "select place, name, agent, side, outcome, problems, verdicts, answer, turns "
                "from eval_results where run_id = %s "
                "order by array_position(array['failed', 'void', 'passed'], outcome), name, place",
                (run,),
            )
            return await cur.fetchall()

    async def last(self, agent: UUID | None, before: int | None = None) -> dict[str, Last]:
        """How each case of this agent, or of loop itself, went the last time, as it is.

        before: only what came before the run with this number.
        """
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """
                select distinct on (e.name) e.name, bool_and(e.outcome = 'passed') as passed,
                       coalesce(r.started_at, r.asked_at) as at, r.id as run
                from eval_results e join eval_runs r on r.id = e.run_id
                where e.outcome <> 'void' and e.side = %s and r.agent_id is not distinct from %s
                  and (%s::bigint is null or r.seq < %s)
                group by e.name, r.id order by e.name, r.seq desc
                """,
                (NOW, agent, before, before),
            )
            return {
                row["name"]: Last(row["passed"], row["at"], row["run"])
                for row in await cur.fetchall()
            }

    async def rate(self, run: UUID, place: int, goal: int, person: str, agrees: bool) -> bool:
        """What somebody says to one verdict of the judge. False if there is no such verdict."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """
                insert into eval_ratings (run_id, place, goal, person, agrees)
                select run_id, place, %(goal)s, %(person)s, %(agrees)s from eval_results
                where run_id = %(run)s and place = %(place)s
                  and %(goal)s >= 0 and %(goal)s < jsonb_array_length(verdicts)
                on conflict (run_id, place, goal, person)
                do update set agrees = excluded.agrees, rated_at = now()
                """,
                {"run": run, "place": place, "goal": goal, "person": person, "agrees": agrees},
            )
            return cur.rowcount == 1

    async def ratings(self, run: UUID, person: str) -> dict[tuple[int, int], bool]:
        """What this person said, by the place of the result and the number of the goal."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select place, goal, agrees from eval_ratings where run_id = %s and person = %s",
                (run, person),
            )
            return {(row["place"], row["goal"]): row["agrees"] for row in await cur.fetchall()}

    async def agreement(self, agent: UUID | None) -> dict[str, tuple[int, int]]:
        """By judge: with how many of its verdicts people agreed, and how many they looked at."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select r.judge, count(*) filter (where t.agrees) as agreed, count(*) as rated "
                "from eval_ratings t join eval_runs r on r.id = t.run_id "
                "where r.agent_id is not distinct from %s group by r.judge order by r.judge",
                (agent,),
            )
            return {row["judge"]: (row["agreed"], row["rated"]) for row in await cur.fetchall()}


async def add(conn: AsyncConnection, run: UUID, place: int, one: Result, agent: str) -> None:
    outcome = "void" if one.void else "failed" if one.problems else "passed"
    verdicts = [[goal, answer.met, answer.reason] for goal, answer in one.verdicts]
    await conn.execute(
        "insert into eval_results (run_id, place, name, agent, side, outcome, problems, "
        "verdicts, answer, turns) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            *(run, place, one.name, agent, one.side, outcome),
            *(Jsonb(_plain(one.problems)), Jsonb(_plain(verdicts))),
            one.text.replace("\0", ""),
            Jsonb(_plain([asdict(turn) for turn in one.turns])),
        ),
    )


def _plain(of: Any) -> Any:
    """Postgres takes no zero bytes, and a model can write one."""
    if isinstance(of, str):
        return of.replace("\0", "")
    if isinstance(of, dict):
        return {key: _plain(one) for key, one in of.items()}
    return [_plain(one) for one in of] if isinstance(of, list | tuple) else of
