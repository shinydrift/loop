"""The HTTP API: queue a run, follow it, decide on its actions and stop it."""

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
from loop_server.connect import gmail_router
from loop_server.db import IdempotencyConflict, NotPending, RunQueue, open_pool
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


def create_app(settings: ApiSettings) -> FastAPI:
    pool = open_pool(settings.database_url)
    queue = RunQueue(pool)
    bearer = HTTPBearer(auto_error=False)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with pool:
            yield

    def authorize(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        expected = settings.api_key.get_secret_value().encode()
        given = credentials.credentials.encode() if credentials else b""
        if not secrets.compare_digest(given, expected):
            raise HTTPException(401, "Missing or wrong API key")

    app = FastAPI(title="loop", lifespan=lifespan)

    sign_ins = make_sign_ins(pool, settings)
    if sign_ins and sign_ins.gmail:
        app.include_router(gmail_router(settings, sign_ins))

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        async with pool.connection(timeout=5) as conn:
            await conn.execute("select 1")
        return {"status": "ok"}

    @app.post("/runs", status_code=202, dependencies=[Depends(authorize)])
    async def create_run(
        body: NewRun,
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=200)] = None,
    ) -> RunView:
        try:
            run = await queue.enqueue(body.message, body.thread_id, idempotency_key)
        except IdempotencyConflict:
            raise HTTPException(409, "Idempotency key was used for a different request") from None
        return RunView.model_validate(run)

    @app.get("/runs/{run_id}", dependencies=[Depends(authorize)])
    async def read_run(run_id: UUID) -> RunView:
        run = await queue.get(run_id)
        if run is None:
            raise HTTPException(404, "No such run")
        return RunView.model_validate(run)

    @app.post("/runs/{run_id}/stop", dependencies=[Depends(authorize)])
    async def stop_run(run_id: UUID) -> RunView:
        run = await queue.stop(run_id)
        if run is None:
            raise HTTPException(404, "No such run")
        return RunView.model_validate(run)

    @app.get("/runs/{run_id}/actions", dependencies=[Depends(authorize)])
    async def list_actions(run_id: UUID) -> list[ActionView]:
        return [ActionView.model_validate(a) for a in await queue.list_actions(run_id)]

    @app.post("/runs/{run_id}/actions/{action_id}/decision", dependencies=[Depends(authorize)])
    async def decide(run_id: UUID, action_id: UUID, body: Decision) -> ActionView:
        try:
            action = await queue.decide(run_id, action_id, body.approve, body.note)
        except NotPending:
            raise HTTPException(409, "This action is no longer waiting for a decision") from None
        if action is None:
            raise HTTPException(404, "No such action")
        return ActionView.model_validate(action)

    @app.get("/runs/{run_id}/events", dependencies=[Depends(authorize)])
    async def list_events(run_id: UUID) -> list[EventView]:
        return [EventView.model_validate(e) for e in await queue.list_events(run_id)]

    @app.get("/threads/{thread_id}/runs", dependencies=[Depends(authorize)])
    async def list_runs(thread_id: UUID) -> list[RunView]:
        return [
            RunView.model_validate(run)
            for run in await queue.list_thread(thread_id)
            if run.purpose is None
        ]

    return app
