"""The HTTP API: queue a run, follow it, decide on its actions and stop it."""

import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from loop_server.config import ApiSettings
from loop_server.connect import connection_router, gmail_router
from loop_server.connections import make_connections
from loop_server.db import IdempotencyConflict, NotPending, Run, RunQueue, open_pool
from loop_server.pages import pages_router
from loop_server.signin import make_sign_ins


class NewRun(BaseModel):
    # Postgres text cannot hold a zero character.
    message: str = Field(min_length=1, max_length=100_000, pattern=r"^[^\x00]+$")
    # Leave out to start a new thread.
    thread_id: UUID | None = None


class RunView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    thread_id: UUID
    status: str
    message: str
    output: str | None
    error: str | None
    attempt: int
    created_at: datetime
    finished_at: datetime | None
    stop_requested: bool


class ActionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    tool: str
    args: dict[str, Any]
    preview: dict[str, Any] | None
    status: str
    note: str | None
    result: str | None
    created_at: datetime
    decided_at: datetime | None


class Decision(BaseModel):
    approve: bool
    # Passed on to the agent when the answer is no.
    note: str | None = Field(default=None, max_length=2_000, pattern=r"^[^\x00]*$")


class EventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    created_at: datetime
    kind: str
    detail: dict[str, Any]
    cost_usd: Decimal | None


class WithoutQuery(logging.Filter):
    """Keeps the one-time codes in the addresses of sign-in pages out of the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                arg.partition("?")[0] if isinstance(arg, str) else arg for arg in record.args
            )
        return True


def create_app(settings: ApiSettings) -> FastAPI:
    logging.getLogger("uvicorn.access").addFilter(WithoutQuery())
    pool = open_pool(settings.database_url)
    queue = RunQueue(pool)
    bearer = HTTPBearer(auto_error=False)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with pool:
            yield

    def authorize(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> str | None:
        """Whose key it is. None for the one that may do everything."""
        given = credentials.credentials.encode() if credentials else b""
        if secrets.compare_digest(given, settings.api_key.get_secret_value().encode()):
            return None
        for person, key in settings.api_keys.items():
            if secrets.compare_digest(given, key.get_secret_value().encode()):
                return person
        raise HTTPException(401, "Missing or wrong API key")

    Caller = Annotated[str | None, Depends(authorize)]

    async def allowed(run_id: UUID, person: Caller) -> Run:
        run = await queue.get(run_id)
        # The same answer for both, so that it does not tell which ids exist.
        if run is None or (person and run.requested_by != person):
            raise HTTPException(404, "No such run")
        return run

    Allowed = Annotated[Run, Depends(allowed)]

    app = FastAPI(title="loop", lifespan=lifespan)

    sign_ins = make_sign_ins(pool, settings)
    if sign_ins and sign_ins.gmail:
        app.include_router(gmail_router(settings, sign_ins))
    if sign_ins:
        app.include_router(connection_router(make_connections(pool, settings, sign_ins)))

    app.include_router(pages_router(pool, settings.public_url, settings.keep_days))

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        async with pool.connection(timeout=5) as conn:
            await conn.execute("select 1")
        return {"status": "ok"}

    @app.post("/runs", status_code=202)
    async def create_run(
        body: NewRun,
        person: Caller,
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=200)] = None,
    ) -> RunView:
        agent = None
        if body.thread_id:
            if person and not any(
                run.requested_by == person for run in await queue.list_thread(body.thread_id)
            ):
                raise HTTPException(404, "No such thread")
            # Not the general one, as the conversation could hold text that it must not act on.
            agent = await queue.agent_of(body.thread_id)
        if person and idempotency_key:
            idempotency_key = f"{person}:{idempotency_key}"
        try:
            run = await queue.enqueue(
                body.message, body.thread_id, idempotency_key, person, agent or "assistant"
            )
        except IdempotencyConflict:
            raise HTTPException(409, "Idempotency key was used for a different request") from None
        return RunView.model_validate(run)

    @app.get("/runs/{run_id}")
    async def read_run(run: Allowed) -> RunView:
        return RunView.model_validate(run)

    @app.post("/runs/{run_id}/stop")
    async def stop_run(run: Allowed) -> RunView:
        return RunView.model_validate(await queue.stop(run.id))

    @app.get("/runs/{run_id}/actions")
    async def list_actions(run: Allowed) -> list[ActionView]:
        return [ActionView.model_validate(a) for a in await queue.list_actions(run.id)]

    @app.post("/runs/{run_id}/actions/{action_id}/decision")
    async def decide(run: Allowed, action_id: UUID, body: Decision, person: Caller) -> ActionView:
        # It can belong to an agent that this run asked.
        actions = await queue.list_actions(run.id)
        asking = next((a.run_id for a in actions if a.id == action_id), run.id)
        try:
            action = await queue.decide(
                asking, action_id, body.approve, body.note, person or "API key"
            )
        except NotPending:
            raise HTTPException(409, "This action is no longer waiting for a decision") from None
        if action is None:
            raise HTTPException(404, "No such action")
        return ActionView.model_validate(action)

    @app.get("/runs/{run_id}/events")
    async def list_events(run: Allowed) -> list[EventView]:
        return [EventView.model_validate(e) for e in await queue.list_events(run.id)]

    @app.get("/threads/{thread_id}/runs")
    async def list_runs(thread_id: UUID, person: Caller) -> list[RunView]:
        return [
            RunView.model_validate(run)
            for run in await queue.list_thread(thread_id)
            if run.purpose is None and (person is None or run.requested_by == person)
        ]

    return app
