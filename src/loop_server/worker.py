"""Takes runs off the queue and drives the agent, resuming from saved steps."""

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import partial
from typing import Any
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph
from psycopg import AsyncConnection

from loop_server import pulls, received
from loop_server.admin import Admin
from loop_server.agents import Built
from loop_server.asking import ASKED, whom_to_ask
from loop_server.config import Settings
from loop_server.conversations import Conversations, Part
from loop_server.custom import PREFIX, AgentRemoved, CustomAgents
from loop_server.db import Run, RunQueue, note_outside_text
from loop_server.dreams import Dreams
from loop_server.goals import Goals
from loop_server.guard import (
    HANDOVER,
    PURPOSE_KEY,
    RUN_KEY,
    DayLimitReached,
    ModelSilent,
    NotTheirPlan,
    SpendCapReached,
    SpendMeter,
)
from loop_server.knowledge import make_knowledge
from loop_server.live import Writer, clear
from loop_server.memory import DREAMER, GOAL_CHECKER, TEAM_DREAMER, Memory, owner_of
from loop_server.models import Models
from loop_server.plan import PlanProblem, PlanUsedUp
from loop_server.retention import delete_old
from loop_server.schedules import Schedules
from loop_server.skills import make_skills
from loop_server.suggestions import Suggestions, expire
from loop_server.tuning import Tuning
from loop_server.work import Work

log = logging.getLogger(__name__)

TIDY_CHECK_SECONDS = 600

HARNESS_FILES = ("/large_tool_results/", "/conversation_history/")

# How notes were once put before a message: a line for each, then an empty one.
OLD_NOTES = re.compile(r"\ANotes from memory:\n(?:\[\d+, \w+\] .*\n)+\n")

# Trying again would only hit the same limit, or hand out more steps.
NOT_RETRIED = (GraphRecursionError, SpendCapReached, AgentRemoved, NotTheirPlan, PlanProblem)


async def execute(
    agent: CompiledStateGraph,
    run: Run,
    max_steps: int,
    meter: SpendMeter,
    conversations: Conversations,
    memory: Memory | None = None,
    knows: str = "",
) -> str | None:
    """Start the run, or continue it from its last saved step.

    Returns the agent's answer, or None if the run now waits for an approval or another agent.
    """
    # The notes, and what the agent knows, are for this run alone. They are never saved in the
    # conversation, because others may go on with it. See context.py.
    notes = ""
    if not run.purpose:
        notes = knows + (await memory.as_text(owner_of(run)) if memory else "")
    part = await conversations.enter(run, notes)
    config = {
        "configurable": {"thread_id": part.saved_as(run.thread_id)},
        "metadata": {RUN_KEY: str(run.id), PURPOSE_KEY: run.purpose},
        "recursion_limit": max_steps,
        "callbacks": [meter],
    }
    state = await agent.aget_state(config)
    started = (state.metadata or {}).get(RUN_KEY) == str(run.id)
    if not started or state.next:
        # None means "carry on"; sending the message again would repeat it.
        new_input = None
        if not started:
            earlier = state.values.get("messages", [])
            text = run.message
            if part.handover and not earlier:
                text = f"Earlier in this conversation:\n{part.handover}\n\nNow:\n{text}"
            message = HumanMessage(text, id=str(run.id))
            new_input = {"messages": [*without_old_notes(earlier), message]}
            files = state.values.get("files") or {}
            if part.carries_files and not earlier:
                files = new_input["files"] = await _files_before(agent, run, part)
            async with conversations.pool.connection() as conn:
                came = await received.with_run(conn, run.id)
            if came:
                placed, told = received.place(came, files)
                message.content = f"{text}\n\n{told}"
                new_input["files"] = {**new_input.get("files", {}), **placed}
        # "sync" saves each step before the next one begins.
        if run.is_live:
            async with Writer(conversations.pool, run.id) as writer:
                async for message, about in agent.astream(
                    new_input, config, stream_mode="messages", durability="sync"
                ):
                    writer.add(message, about.get("langgraph_node"))
        else:
            await agent.ainvoke(new_input, config, durability="sync")
        state = await agent.aget_state(config)
    if state.next:
        return None
    last = state.values["messages"][-1]
    return last.text if isinstance(last, AIMessage) else ""


async def _files_before(agent: CompiledStateGraph, run: Run, part: Part) -> dict[str, Any]:
    """What the agent wrote down in the part before. Not what the harness moved out of its way."""
    before = Part(part.number - 1, None).saved_as(run.thread_id)
    state = await agent.aget_state({"configurable": {"thread_id": before}})
    files = state.values.get("files") or {}
    return {path: file for path, file in files.items() if not path.startswith(HARNESS_FILES)}


def without_old_notes(messages: Sequence[AnyMessage]) -> list[AnyMessage]:
    """What replaces messages from when notes were still saved with them, by the same id."""
    cleaned = []
    for message in messages:
        if isinstance(message, HumanMessage) and isinstance(message.content, str):
            text = OLD_NOTES.sub("", message.content)
            if text != message.content:
                cleaned.append(HumanMessage(text, id=message.id))
    return cleaned


# A model that said nothing gets this many tries. In between, the run gives up its place.
SILENT_TRIES = 2
SILENT_PAUSE = 30

# For so many nights, a run waits for a limit to start over.
MAX_NIGHTS = 3


class Worker:
    # Whether a run goes on later when a daily limit is reached, or the Claude plan is used up.
    puts_off = True

    def __init__(
        self,
        queue: RunQueue,
        agent: CompiledStateGraph,
        settings: Settings,
        others: Mapping[str, CompiledStateGraph] | None = None,
        build_custom: Callable[..., Awaitable[Built]] | None = None,
        models: Models | None = None,
        build_itself: Callable[[BaseChatModel | None], Awaitable[CompiledStateGraph]] | None = None,
    ) -> None:
        """models: those that admins can choose from.
        build_itself: makes the assistant as it is now, with one of them or the usual one."""
        self.queue = queue
        self.agents = {"assistant": agent, **(others or {})}
        self.build_custom = build_custom
        self.models = models
        self.build_itself = build_itself
        self.tuning = Tuning(queue.pool)
        self.settings = settings
        self.price = settings.price()
        self.schedules = Schedules(queue.pool)
        self.custom = CustomAgents(queue.pool)
        self.work = Work(queue.pool)
        self.itself = Admin(
            queue.pool, make_skills(settings, queue.pool), settings.assistant_skills
        )
        self.memory = Memory(queue.pool)
        self.suggestions = Suggestions(queue.pool, self.itself, make_knowledge(settings))
        self.dreams = Dreams(self.suggestions)
        self.goals = Goals(queue.pool)
        self.conversations = Conversations(queue.pool)
        self._tidied_at = float("-inf")

    async def serve(self, stop: asyncio.Event) -> None:
        """Work until stop is set, then hand unfinished runs back."""
        active: dict[asyncio.Task, UUID] = {}
        places = self.settings.concurrency
        # A new limit in the settings starts the worker again. So this is when to look.
        rechecked = False
        stopping = asyncio.create_task(stop.wait())
        try:
            while not stop.is_set():
                try:
                    await self.start_due()
                except Exception:
                    log.exception("could not start scheduled work; trying again")
                run = None
                if len(active) < places:
                    try:
                        if not rechecked:
                            await self.queue.try_put_off()
                            rechecked = True
                        run = await self.queue.claim(
                            self.settings.lease_seconds,
                            self.settings.max_attempts,
                            holds=list(active.values()),
                            most_for_one=max(places - 1, 1),
                        )
                    except Exception:
                        log.exception("could not read the queue; trying again")
                if run:
                    task = asyncio.create_task(self.process(run))
                    active[task] = run.id
                    task.add_done_callback(lambda done: active.pop(done, None))
                else:
                    await asyncio.wait(
                        {stopping, *active},
                        timeout=self.settings.poll_seconds,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
        finally:
            stopping.cancel()
            tasks = list(active)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def start_due(self) -> None:
        """Queue the work that is due by the clock."""
        while await self.schedules.fire_due() or await self.custom.fire_due():
            pass
        while await self.work.fire_due():
            pass
        while await self.suggestions.save_next():
            pass
        if time.monotonic() - self._tidied_at > TIDY_CHECK_SECONDS:
            await self.queue.expire_actions(self.settings.approval_hours)
            if self.settings.keep_days:
                await delete_old(self.queue.pool, self.settings.keep_days)
            await clear(self.queue.pool)
            await self.memory.queue_tidying()
            await expire(self.queue.pool)
            plan = self.settings.claude_person if self.settings.uses_plan else None
            if self.settings.max_goal_usd and GOAL_CHECKER in self.agents:
                await self.goals.queue_checks(only_for=plan)
            if self.settings.max_dream_usd and DREAMER in self.agents:
                await self.dreams.queue_dreams(only_for=plan)
                await self.dreams.queue_team_dreams(only_for=plan)
            self._tidied_at = time.monotonic()

    async def process(self, run: Run) -> None:
        log.info("run %s: attempt %s", run.id, run.attempt)
        meter = SpendMeter(self.queue, self.settings, self.price, run.id)
        work = asyncio.create_task(self._execute(run, meter))
        lease = asyncio.create_task(self._hold_lease(run))
        try:
            await asyncio.wait({work, lease}, return_when=asyncio.FIRST_COMPLETED)
            if work.done():
                await self._record(run, work, meter)
                return
            reason = lease.result()
            log.warning("run %s: ending early, lease says %r", run.id, reason)
            await _stop(work)
            if reason == "stop":
                await self.queue.mark_stopped(run)
        except asyncio.CancelledError:
            await _stop(work)
            await self.queue.release(run)
            raise
        except Exception:
            # The lease runs out and another attempt picks up the saved result.
            log.exception("run %s: could not record the result", run.id)
        finally:
            await _stop(work)
            await _stop(lease)

    async def _chosen_model(self, run: Run) -> str | None:
        """The model that an admin chose for the agent of this run, if there is one."""
        chosen = await self.tuning.model_of_run(run.agent) if self.models else None
        if chosen and (problem := self.models.problem(chosen)):
            # Someone took its key out of the settings since.
            log.warning("run %s: goes on with the usual model. %s", run.id, problem)
            return None
        return chosen

    async def _execute(self, run: Run, meter: SpendMeter) -> str | None:
        is_own, knows, without_notes = True, "", False
        chosen = await self._chosen_model(run)
        if run.agent in (DREAMER, TEAM_DREAMER):
            meter.most = self.settings.max_dream_usd
        elif run.agent == GOAL_CHECKER:
            meter.most = self.settings.max_goal_usd
        if chosen:
            meter.use(self.models.settings_for(chosen))
        if self.build_custom and run.agent.startswith(PREFIX):
            others = {"model": self.models.get(chosen)} if chosen else {}
            async with self.queue.pool.connection() as conn:
                if await received.came_to(conn, run.thread_id):
                    others["with_files"] = True
            built = await self.build_custom(run.agent, run.requested_by, **others)
            agent, is_own, knows = built.graph, built.is_own, built.knows
            without_notes = built.without_notes
            if run.asked_by and not is_own:
                # Its answer goes to the assistant, which can do more than this agent.
                async with self.queue.pool.connection() as conn:
                    await note_outside_text(conn, run.id)
            if run.asked_by:
                knows += ASKED
        else:
            # A run whose agent is missing fails. It must not reach the general one, which has
            # more tools.
            agent = self.agents.get(run.agent)
            if run.agent == "assistant" and self.build_itself:
                # Each time, as an admin may have changed how its tools can be used.
                agent = await self.build_itself(self.models.get(chosen) if chosen else None)
            if run.agent == "assistant" and self.build_custom:
                knows = await whom_to_ask(self.custom, run.requested_by)
                knows += await self.itself.as_text()
        # Notes are private to a person. A pull request could talk its agent into repeating them,
        # and so could the instructions that someone else wrote for one.
        strangers = await pulls.began_with_one(self.queue.pool, run.thread_id)
        sees_notes = is_own and not (strangers or without_notes) and run.agent != pulls.AGENT
        memory = self.memory if sees_notes else None
        return await execute(
            agent, run, self.settings.max_steps, meter, self.conversations, memory, knows
        )

    async def _record(self, run: Run, work: asyncio.Task, meter: SpendMeter) -> None:
        error = work.exception()
        if error is None:
            answer = work.result()
            if answer is None:
                await self.queue.wait(run)
                log.info("run %s: waiting for approval or another agent", run.id)
            elif run.purpose == HANDOVER:
                if answer.strip():
                    await self.conversations.hand_over(run, answer)
                await self.queue.succeed(run, answer)
                log.info("run %s: the conversation goes on in a new part", run.id)
            else:
                await self.queue.succeed(run, answer, partial(self._keep_short, run))
                log.info("run %s: succeeded", run.id)
            return
        text = f"{type(error).__name__}: {error}"
        # The next message would have to wait for a handover. It can go without.
        if isinstance(error, DayLimitReached | PlanUsedUp) and self.puts_off and not run.purpose:
            if await self.queue.days_put_off(run.id) < MAX_NIGHTS:
                await self.queue.put_off(run, text, error.until)
                log.info("run %s: waits for %s. %s", run.id, error.until, error)
                return
        log.error("run %s: attempt %s failed", run.id, run.attempt, exc_info=error)
        silent = await self.queue.silent_calls(run.id) if meter.silent else 0
        if silent >= SILENT_TRIES:
            silence = ModelSilent(
                "The model does not answer at the moment. Please try again later."
            )
            await self.queue.fail(run, f"{type(silence).__name__}: {silence}")
        elif (
            run.purpose
            or isinstance(error, NOT_RETRIED)
            or run.attempt >= self.settings.max_attempts
        ):
            await self.queue.fail(run, text)
        else:
            pause = SILENT_PAUSE if silent else min(2**run.attempt, 60)
            await self.queue.retry(run, text, delay_seconds=pause)

    async def _keep_short(self, run: Run, conn: AsyncConnection) -> None:
        tokens = self.settings.conversation_tokens
        try:
            async with conn.transaction():  # Undone alone if it fails.
                await self.conversations.ask_for_handover(conn, run, tokens)
        except Exception:
            # The answer is saved all the same. The next one tries again.
            log.exception("run %s: could not ask for a handover", run.id)

    async def _hold_lease(self, run: Run) -> str:
        """Renew the lease until the run must end. Returns "stop" or "lost"."""
        lease_seconds = self.settings.lease_seconds
        # Counted from before each renewal, so this never outlasts the real lease.
        deadline = time.monotonic() + lease_seconds * 0.9
        while True:
            # Renewing is also how a worker hears about a stop, so do it often.
            await asyncio.sleep(min(lease_seconds / 4, 2))
            asked_at = time.monotonic()
            try:
                async with asyncio.timeout(max(deadline - asked_at, 0)):
                    state = await self.queue.renew(run, lease_seconds)
                if state != "held":
                    return state
                deadline = asked_at + lease_seconds * 0.9
            except Exception:
                log.warning("run %s: could not renew the lease", run.id, exc_info=True)
                if time.monotonic() >= deadline:
                    return "lost"


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
