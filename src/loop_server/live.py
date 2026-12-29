"""Passes on an answer while the model writes it, from the worker to whoever follows the run.

The two share only the database. So the worker saves the text there a few times a second, and the
API looks as often. The answer that counts is the one that the run ends with.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import UUID

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from loop_server.db import EVENT, RUN, Action, Event, Run, RunQueue, clean

log = logging.getLogger(__name__)

# How often the worker saves the text, and how often the API looks for more.
SECONDS = 0.3
# How often it looks at a run that waits for a person, or for its turn.
IDLE_SECONDS = 1
# Something is sent at least this often, as proxies end connections on which nothing happens.
QUIET_SECONDS = 15
# The step of the agent in which its model answers. Others can call one too, such as for a summary.
ANSWERS = "model"


class Writer:
    """Saves what the model writes in one run, as long as the run is worked on."""

    def __init__(self, pool: AsyncConnectionPool, run_id: UUID) -> None:
        self.pool = pool
        self.run_id = run_id
        self.message = ""
        self.text = ""
        self.has_more = False

    async def __aenter__(self) -> "Writer":
        self.saving = asyncio.create_task(self._keep_saving())
        return self

    async def __aexit__(self, *_: object) -> None:
        self.saving.cancel()
        await asyncio.gather(self.saving, return_exceptions=True)
        await self._save()

    def add(self, message: BaseMessage, step: str | None) -> None:
        """Take a piece of a message, or a whole one from a model that does not send pieces."""
        if step != ANSWERS or not isinstance(message, AIMessage):
            return
        is_new = message.id != self.message
        if not is_new and not isinstance(message, AIMessageChunk):
            return  # All of its pieces were here before.
        if not message.text:
            return
        self.text = message.text if is_new else self.text + message.text
        self.message, self.has_more = message.id or "", True

    async def _keep_saving(self) -> None:
        while True:
            await asyncio.sleep(SECONDS)
            await self._save()

    async def _save(self) -> None:
        if not self.has_more:
            return
        self.has_more = False
        try:
            async with self.pool.connection() as conn:
                await conn.execute(
                    "insert into live_answers values (%s, %s, %s) on conflict (run_id) "
                    "do update set message = excluded.message, text = excluded.text",
                    (self.run_id, self.message, clean(self.text)),
                )
        except Exception:
            # Whoever follows it gets all of the answer at the end.
            log.warning("run %s: could not pass on its text", self.run_id, exc_info=True)


async def clear(pool: AsyncConnectionPool) -> None:
    """Drop the text of runs that are over, as each has its answer."""
    async with pool.connection() as conn:
        await conn.execute(
            "delete from live_answers l using runs r "
            "where r.id = l.run_id and r.finished_at is not null"
        )


class Follower:
    """What happens in a run, as server-sent events, until it is over.

    status: how the run is doing, at first and whenever that changes
    step: a line of its log. Its id lets a client go on from there
    waiting: actions that need a person's yes
    text: a piece of what the model writes. "new" says that it replaces what came before
    done: the run with its answer, which is the last event
    """

    def __init__(
        self,
        queue: RunQueue,
        show_run: Callable[[Run], BaseModel],
        show_event: Callable[[Event], BaseModel],
        show_action: Callable[[Action], BaseModel],
    ) -> None:
        self.queue = queue
        self.show_run = show_run
        self.show_event = show_event
        self.show_action = show_action

    async def follow(self, run_id: UUID, last_step: int = 0) -> AsyncIterator[str]:
        status, message, text, asked = None, None, "", []
        sent_at = time.monotonic()
        while True:
            # The run before the rest, so that nothing is missing once it is over.
            run, steps, live = await self._look(run_id, last_step)
            parts = []
            if run.status != status:
                status = run.status
                if not run.finished_at:
                    parts.append(_event("status", self.show_run(run)))
            for step in steps:
                last_step = step.id
                parts.append(_event("step", self.show_event(step), step.id))
            if live and (live["message"] != message or len(live["text"]) > len(text)):
                is_new = live["message"] != message
                more = live["text"] if is_new else live["text"][len(text) :]
                message, text = live["message"], live["text"]
                parts.append(_event("text", {"text": more, "new": is_new}))
            if run.status == "waiting":
                found = await self.queue.list_actions(run_id)
                pending = [one for one in found if one.status == "pending"]
                if pending and [one.id for one in pending] != asked:
                    shown = [self.show_action(one).model_dump(mode="json") for one in pending]
                    parts.append(_event("waiting", {"actions": shown}))
                asked = [one.id for one in pending]
            if run.finished_at:
                if run.output and run.output != text:
                    is_new = not text or not run.output.startswith(text)
                    more = run.output if is_new else run.output[len(text) :]
                    parts.append(_event("text", {"text": more, "new": is_new}))
                parts.append(_event("done", self.show_run(run)))
            if not parts and time.monotonic() - sent_at > QUIET_SECONDS:
                parts.append(": still here\n\n")
            if parts:
                sent_at = time.monotonic()
                yield "".join(parts)
            if run.finished_at:
                return
            await asyncio.sleep(SECONDS if run.status == "running" else IDLE_SECONDS)

    async def _look(
        self, run_id: UUID, last_step: int
    ) -> tuple[Run, list[Event], dict[str, Any] | None]:
        async with self.queue.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Run))
            await cur.execute(f"select {RUN} from runs where id = %s", (run_id,))
            run = await cur.fetchone()
            cur = conn.cursor(row_factory=class_row(Event))
            await cur.execute(
                f"select {EVENT} from run_events where run_id = %s and id > %s order by id",
                (run_id, last_step),
            )
            steps = await cur.fetchall()
            cur = await conn.execute(
                "select message, text from live_answers where run_id = %s", (run_id,)
            )
            return run, steps, await cur.fetchone()


def _event(name: str, data: BaseModel | dict[str, Any], id: int | None = None) -> str:
    # JSON has no line breaks of its own, so nothing in it can end the event.
    text = data.model_dump_json() if isinstance(data, BaseModel) else json.dumps(data)
    return f"event: {name}\n{f'id: {id}\n' if id else ''}data: {text}\n\n"
