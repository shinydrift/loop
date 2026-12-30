"""Runs the tests that somebody asks for in the web application.

The application only writes down what to run, as it has no models to work with. The worker takes one
such run at a time, next to its other work, as all of them use the same throwaway database.
"""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from loop_server.asking import can_be_asked
from loop_server.config import PLAN, Settings
from loop_server.connections import Connections
from loop_server.custom import CustomAgent, CustomAgents, Refused
from loop_server.documents import Documents
from loop_server.evals import (
    BadCase,
    Case,
    Costs,
    Reach,
    Result,
    Subject,
    alone,
    evaluate,
    kind_of,
    misfit,
)
from loop_server.goals import Goal, Goals
from loop_server.knowledge import Knowledge, Unavailable
from loop_server.loom import Loom
from loop_server.models import Models
from loop_server.scores import NAMES, add
from loop_server.skills import Skills

log = logging.getLogger(__name__)

LOOK_SECONDS = 2
# Of one person, that are not over.
MOST_WAITING = 3


@dataclass(frozen=True)
class Cast:
    """The models of a run: for the agent, for the judge, and for the played people and systems."""

    agent: str
    judge: str
    person: str


class Practice:
    """What the web application does with runs of tests."""

    def __init__(self, pool: AsyncConnectionPool, settings: Settings, models: Models) -> None:
        self.pool = pool
        self.settings = settings
        self.models = models
        self.goals = Goals(pool)

    async def choices(self) -> list[str]:
        # The first time, this loads what each provider needs.
        return await asyncio.to_thread(self.models.usable)

    def judge_for(self, model: str, usable: list[str]) -> str:
        """One that is not the agent's own model, as that would be kind to its own mistakes. From
        the same provider, so that nobody pays another one without having chosen that."""
        provider, _, _ = model.partition(":")
        costs = {one: self.models.settings_for(one).price().output for one in {*usable, model}}
        others = [one for one in usable if one != model and one.partition(":")[0] == provider]
        others.sort(key=lambda one: costs[one])
        # Rather a stronger one than the agent, and else the strongest that there is.
        stronger = [one for one in others if costs[one] > costs[model]]
        return (stronger[:1] or others[-1:] or [model])[0]

    async def left_today(self, person: str) -> Decimal:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select coalesce(sum(cost_usd), 0) as spent from eval_runs where asked_by = %s "
                "and asked_at >= date_trunc('day', now() at time zone 'utc') at time zone 'utc'",
                (person,),
            )
            return max(self.settings.max_eval_usd - (await cur.fetchone())["spent"], Decimal(0))

    async def start(
        self,
        person: str,
        agent: CustomAgent | None,
        cases: Mapping[str, Case],
        cast: Cast,
        candidate: dict[str, Any] | None = None,
    ) -> UUID:
        """candidate: a change to compare with, as "form" and "setup". Raises Refused."""
        if not self.settings.max_eval_usd:
            raise Refused("Running tests is turned off on this server.")
        if not cases:
            raise Refused("There is no test to run yet. Add one first.")
        for model in {cast.agent, cast.judge, cast.person}:
            if model.startswith(f"{PLAN}:") and person != self.settings.claude_person:
                raise Refused(
                    "This server works with one person's own Claude plan, which may not do work "
                    "for anyone else. So only they can run tests."
                )
            if problem := await asyncio.to_thread(self.models.problem, model):
                raise Refused(problem)
        if agent:
            for name, case in cases.items():
                if problem := misfit(case, kind_of(agent)):
                    raise Refused(f"{name}: {problem}")
        if not await self.left_today(person):
            raise Refused(
                f"Your tests have used up the ${self.settings.max_eval_usd} for today. The day "
                "ends at midnight UTC."
            )
        id = uuid4()
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("lock table eval_runs in share row exclusive mode")
            cur = await conn.execute(
                "select count(*) as n from eval_runs "
                "where asked_by = %s and status in ('waiting', 'running')",
                (person,),
            )
            if (await cur.fetchone())["n"] >= MOST_WAITING:
                raise Refused(f"{MOST_WAITING} of your runs are not over yet. Wait for one.")
            bodies = {
                name: case.model_dump(mode="json", exclude_defaults=True)
                for name, case in cases.items()
            }
            goals = await self.goals.of(agent.id if agent else None)
            kept = [{"id": str(one.id), "text": one.text} for one in goals]
            await conn.execute(
                "insert into eval_runs (id, status, model, judge, person, asked_by, agent_id, "
                "cases, goals, candidate) "
                "values (%s, 'waiting', %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    *(id, cast.agent, cast.judge, cast.person, person),
                    *(agent.id if agent else None, Jsonb(bodies)),
                    Jsonb(kept),
                    Jsonb(candidate) if candidate else None,
                ),
            )
        return id

    async def stop(self, id: UUID) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "update eval_runs set stop_asked = true, "
                "status = case when status = 'waiting' then 'stopped' else status end, "
                "finished_at = case when status = 'waiting' then now() end "
                "where id = %s and status in ('waiting', 'running')",
                (id,),
            )


def with_change(agent: CustomAgent, setup: Mapping[str, Any]) -> CustomAgent:
    """The agent as it would be, from what would be saved."""
    return replace(
        agent,
        version=uuid4(),
        instructions=setup["instructions"],
        tools=sorted(set(setup["tools"])),
        skills=sorted(set(setup["skills"])),
        watches=setup.get("watch_repositories") or [],
        watches_inbox=bool(setup.get("watch_inbox")),
        without_notes=bool(setup.get("without_notes")),
    )


class Runner:
    """The part of it in the worker."""

    def __init__(
        self,
        pool: AsyncConnectionPool,
        settings: Settings,
        models: Models,
        skills: Skills | None = None,
        business: Loom | None = None,
        known: Knowledge | None = None,
        written: Documents | None = None,
        connected: Connections | None = None,
    ) -> None:
        self.pool = pool
        self.settings = settings
        self.models = models
        self.practice = Practice(pool, settings, models)
        self.agents = CustomAgents(pool)
        self.skills = skills
        self.business = business
        self.known = known
        self.written = written
        self.connected = connected

    async def serve(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                if await self.run_next(stop):
                    continue
            except Exception:
                log.exception("could not run tests; trying again")
            try:
                await asyncio.wait_for(stop.wait(), LOOK_SECONDS)
            except TimeoutError:
                pass

    async def run_next(self, stop: asyncio.Event | None = None) -> bool:
        """Whether there was a run, which is over now."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select 1 from eval_runs where status in ('waiting', 'running') limit 1"
            )
            if await cur.fetchone() is None:
                return False
        async with alone(self.settings.database_url) as is_alone:
            if not is_alone:
                return False
            async with self.pool.connection() as conn, conn.transaction():
                # Nobody else runs tests now, so whoever began these is gone.
                await conn.execute(
                    "update eval_runs set status = 'failed', finished_at = now(), "
                    "problem = 'The server was restarted in between. Run it again.' "
                    "where status = 'running'"
                )
                cur = await conn.execute(
                    "update eval_runs set status = 'running', started_at = now() where id = "
                    "(select id from eval_runs where status = 'waiting' order by seq limit 1) "
                    "returning id, model, judge, person, asked_by, agent_id, cases, goals, "
                    "candidate"
                )
                row = await cur.fetchone()
            if row is None:
                return False
            log.info("tests %s: %s for %s", row["id"], len(row["cases"]), row["asked_by"])
            status, problem = await self._run(row, stop or asyncio.Event())
            async with self.pool.connection() as conn:
                await conn.execute(
                    "update eval_runs set status = %s, problem = %s, finished_at = now() "
                    "where id = %s",
                    (status, problem, row["id"]),
                )
        return True

    async def _run(self, row: Mapping[str, Any], stop: asyncio.Event) -> tuple[str, str | None]:
        work = asyncio.create_task(self._evaluate(row))
        try:
            while not work.done():
                await asyncio.wait({work}, timeout=LOOK_SECONDS / 2)
                if work.done():
                    break
                if stop.is_set():
                    return "failed", "The server was restarted in between. Run it again."
                if await self._stop_asked(row["id"]):
                    return "stopped", None
            await work
        except (BadCase, Refused, ValueError) as error:
            return "failed", str(error)
        except Unavailable:
            return "failed", "What the agent knows could not be loaded. Try again later."
        except Exception:
            log.exception("tests %s failed", row["id"])
            return "failed", "Something went wrong on the server. Its log says more."
        finally:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
        return "done", None

    async def _stop_asked(self, id: UUID) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute("select stop_asked from eval_runs where id = %s", (id,))
            return (await cur.fetchone())["stop_asked"]

    async def _evaluate(self, row: Mapping[str, Any]) -> None:
        person = row["asked_by"]
        cases = {name: Case.model_validate(body) for name, body in row["cases"].items()}
        everyone = await self.agents.all()
        subject = None
        if row["agent_id"]:
            agent = next((one for one in everyone if one.id == row["agent_id"]), None)
            if agent is None:
                raise Refused("The agent was removed.")
            changed = row["candidate"] and with_change(agent, row["candidate"]["setup"])
            subject = Subject(agent, changed or None)
        team = {one.name: one for one in everyone if one.is_shown_to(person) and can_be_asked(one)}
        named = {helper.name for case in cases.values() for helper in case.agents}
        used = [subject.now] if subject else [team[name] for name in named if name in team]
        knows = {
            one.id: await self.known.entries(one.id, person)
            for one in used
            if self.known and "knowledge" in one.tools
        }
        reach = Reach(
            skills=await self.skills.current() if self.skills else None,
            business=self.business,
            connected=self.connected,
            modes=await self.agents.toolbox.modes(),
            written=self.written,
            knows=knows,
            team=team,
        )
        places = iter(range(1_000_000))

        async def tell(result: Result, costs: Costs) -> None:
            kind = cases[result.name].agent
            name = subject.now.name if subject else NAMES.get(kind, kind)
            async with self.pool.connection() as conn, conn.transaction():
                await add(conn, row["id"], next(places), result, name)
                await conn.execute(
                    "update eval_runs set cost_usd = %s where id = %s", (costs.total, row["id"])
                )

        settings, judge, played = (
            self.models.settings_for(row[of]) for of in ("model", "judge", "person")
        )
        most = await self.practice.left_today(person)
        if not most:
            raise Refused("Your tests have used up what they may cost today.")
        await evaluate(
            *(cases, settings, judge, lambda used: self.models.get(used.model), most),
            tell=tell,
            person_settings=played,
            subject=subject,
            reach=reach,
            goals=[Goal(UUID(one["id"]), one["text"], person, None) for one in row["goals"]],
        )
