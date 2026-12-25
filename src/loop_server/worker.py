"""Takes runs off the queue and drives the agent, resuming from saved steps."""

import asyncio
import logging
import time

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph

from loop_server.config import Settings
from loop_server.db import Run, RunQueue

log = logging.getLogger(__name__)

# Saved with each checkpoint, to tell which run it came from.
RUN_KEY = "loop_run_id"


async def execute(agent: CompiledStateGraph, run: Run, max_steps: int) -> str:
    """Start the run, or continue it from its last saved step."""
    config = {
        "configurable": {"thread_id": str(run.thread_id)},
        "metadata": {RUN_KEY: str(run.id)},
        "recursion_limit": max_steps,
    }
    state = await agent.aget_state(config)
    started = (state.metadata or {}).get(RUN_KEY) == str(run.id)
    if not started or state.next:
        # None means "carry on"; sending the message again would repeat it.
        new_input = None if started else {"messages": [HumanMessage(run.message, id=str(run.id))]}
        # "sync" saves each step before the next one begins.
        await agent.ainvoke(new_input, config, durability="sync")
        state = await agent.aget_state(config)
    last = state.values["messages"][-1]
    return last.text if isinstance(last, AIMessage) else ""


class Worker:
    def __init__(self, queue: RunQueue, agent: CompiledStateGraph, settings: Settings) -> None:
        self.queue = queue
        self.agent = agent
        self.settings = settings

    async def serve(self, stop: asyncio.Event) -> None:
        """Work until stop is set, then hand unfinished runs back."""
        active: set[asyncio.Task] = set()
        stopping = asyncio.create_task(stop.wait())
        try:
            while not stop.is_set():
                run = None
                if len(active) < self.settings.concurrency:
                    try:
                        run = await self.queue.claim(
                            self.settings.lease_seconds, self.settings.max_attempts
                        )
                    except Exception:
                        log.exception("could not read the queue; trying again")
                if run:
                    task = asyncio.create_task(self.process(run))
                    active.add(task)
                    task.add_done_callback(active.discard)
                else:
                    await asyncio.wait(
                        {stopping, *active},
                        timeout=self.settings.poll_seconds,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
        finally:
            stopping.cancel()
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)

    async def process(self, run: Run) -> None:
        log.info("run %s: attempt %s", run.id, run.attempt)
        work = asyncio.create_task(execute(self.agent, run, self.settings.max_steps))
        lease = asyncio.create_task(self._hold_lease(run))
        try:
            await asyncio.wait({work, lease}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                log.warning("run %s: lease lost, stopping", run.id)
                return
            await self._record(run, work)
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

    async def _record(self, run: Run, work: asyncio.Task) -> None:
        error = work.exception()
        if error is None:
            await self.queue.succeed(run, work.result())
            log.info("run %s: succeeded", run.id)
            return
        log.error("run %s: attempt %s failed", run.id, run.attempt, exc_info=error)
        text = f"{type(error).__name__}: {error}"
        # Retrying a run that hit the step limit would only hand it more steps.
        if isinstance(error, GraphRecursionError) or run.attempt >= self.settings.max_attempts:
            await self.queue.fail(run, text)
        else:
            await self.queue.retry(run, text, delay_seconds=min(2**run.attempt, 60))

    async def _hold_lease(self, run: Run) -> None:
        """Renew the lease until it is lost, then return."""
        lease_seconds = self.settings.lease_seconds
        # Counted from before each renewal, so this never outlasts the real lease.
        deadline = time.monotonic() + lease_seconds * 0.9
        while True:
            await asyncio.sleep(lease_seconds / 4)
            asked_at = time.monotonic()
            try:
                async with asyncio.timeout_at(
                    asyncio.get_running_loop().time() + max(deadline - asked_at, 0)
                ):
                    if not await self.queue.renew(run, lease_seconds):
                        return
                deadline = asked_at + lease_seconds * 0.9
            except Exception:
                log.warning("run %s: could not renew the lease", run.id, exc_info=True)
                if time.monotonic() >= deadline:
                    return


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
