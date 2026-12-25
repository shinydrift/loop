"""The HTTP API: queue a run and read its result."""

import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from loop_server.config import ApiSettings
from loop_server.db import IdempotencyConflict, RunQueue, open_pool


class NewRun(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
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

    @app.get("/threads/{thread_id}/runs", dependencies=[Depends(authorize)])
    async def list_runs(thread_id: UUID) -> list[RunView]:
        return [RunView.model_validate(run) for run in await queue.list_thread(thread_id)]

    return app
