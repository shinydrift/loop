"""Keeps what "loop-server eval" found, and shows it in the web application.

Only for admins: a case can be made from a real email, and then its result quotes that.
"""

import os
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from loop_server.evals import Case, Costs, Result
from loop_server.traces import ITSELF

MOST_RUNS = 30
# The folder of cases made from real work, which Git ignores.
PRIVATE = "private/"
NAMES = {"assistant": ITSELF, "pull_requests": "pull-requests"}


@dataclass(frozen=True)
class EvalRun:
    id: UUID
    model: str
    judge: str
    cost_usd: float
    started_at: datetime
    # Of the cases that said something about the agent.
    passed: int
    cases: int
    void: int


@dataclass(frozen=True)
class EvalResult:
    name: str
    agent: str
    outcome: str
    problems: list[str]
    # Each requirement, whether it was met, or None if it never came up, and why.
    verdicts: list[tuple[str, bool | None, str]]
    answer: str

    @property
    def met(self) -> int:
        return sum(met is True for _, met, _ in self.verdicts)


@dataclass(frozen=True)
class Standing:
    """How an agent did, by the last time that each of its cases said something."""

    agent: str
    passed: int
    cases: int
    failing: list[str]


def folder() -> Path:
    """Where the cases are, unless someone names another folder."""
    return Path(os.environ.get("LOOP_CONFIG_FILE", ".env")).parent / "evals"


def case_names() -> list[str]:
    there = folder()
    return sorted(str(path.relative_to(there).with_suffix("")) for path in there.rglob("*.yaml"))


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
        """models: of the agents, of the judge and of the played people."""
        id, talks = uuid4(), any(case.conversation for case in cases.values())
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "insert into eval_runs (id, model, judge, person, cost_usd, started_at) "
                "values (%s, %s, %s, %s, %s, %s)",
                (id, models[0], models[1], models[2] if talks else None, costs.total, began),
            )
            for place, one in enumerate(results):
                agent = cases[one.name].agent
                outcome = "void" if one.void else "failed" if one.problems else "passed"
                verdicts = [[goal, answer.met, answer.reason] for goal, answer in one.verdicts]
                await conn.execute(
                    "insert into eval_results (run_id, place, name, agent, outcome, problems, "
                    "verdicts, answer) values (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        *(id, place, one.name, NAMES.get(agent, agent), outcome),
                        *(Jsonb(_plain(one.problems)), Jsonb(_plain(verdicts))),
                        one.text.replace("\0", ""),
                    ),
                )
        return id

    async def runs(self) -> list[EvalRun]:
        """The newest first."""
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(EvalRun))
            # A case that was repeated has passed if it did each time.
            await cur.execute(
                """
                with cases as (
                    select run_id, name, bool_and(outcome = 'passed')
                             filter (where outcome <> 'void') as passed
                    from eval_results group by run_id, name
                )
                select r.id, r.model, r.judge, r.cost_usd::float, r.started_at,
                       count(*) filter (where c.passed) as passed, count(c.passed) as cases,
                       count(c.name) - count(c.passed) as void
                from eval_runs r left join cases c on c.run_id = r.id
                group by r.id order by r.seq desc limit %s
                """,
                (MOST_RUNS,),
            )
            return await cur.fetchall()

    async def results(self, run: UUID) -> list[EvalResult]:
        """What failed comes first."""
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(EvalResult))
            await cur.execute(
                "select name, agent, outcome, problems, verdicts, answer from eval_results "
                "where run_id = %s "
                "order by array_position(array['failed', 'void', 'passed'], outcome), name, place",
                (run,),
            )
            return await cur.fetchall()

    async def standings(self) -> list[Standing]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """
                select distinct on (e.name) e.name, e.agent,
                       bool_and(e.outcome = 'passed') as passed
                from eval_results e join eval_runs r on r.id = e.run_id
                where e.outcome <> 'void' group by e.name, e.agent, r.seq
                order by e.name, r.seq desc
                """
            )
            by_agent = defaultdict(list)
            for row in await cur.fetchall():
                by_agent[row["agent"]].append(row)
        return [
            Standing(
                agent,
                sum(row["passed"] for row in rows),
                len(rows),
                [row["name"] for row in rows if not row["passed"]],
            )
            for agent, rows in sorted(by_agent.items())
        ]


def _plain(of: list) -> list:
    """Postgres takes no zero bytes, and a model can write one."""
    return [
        _plain(one)
        if isinstance(one, list)
        else one.replace("\0", "")
        if isinstance(one, str)
        else one
        for one in of
    ]
