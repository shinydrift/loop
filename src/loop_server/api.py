"""The HTTP API: send an agent a message, follow what it does, decide on its actions and stop it.

Nobody chooses a model here. That is part of how an agent is set up.
"""

import logging
import secrets
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.errors import DataError, QueryCanceled
from pydantic import BaseModel, ConfigDict, Field

from loop_server.asking import can_be_asked
from loop_server.config import ApiSettings
from loop_server.connect import WithoutQuery, connection_router, mail_router
from loop_server.connections import make_connections
from loop_server.custom import CustomAgents, Refused
from loop_server.db import IdempotencyConflict, NotPending, Run, RunQueue, open_pool
from loop_server.desk import Desk
from loop_server.given import Given, contents, files_with
from loop_server.keys import Keys
from loop_server.knowledge import make_knowledge
from loop_server.live import Follower
from loop_server.manage_api import manage_router
from loop_server.models import Models
from loop_server.office import Office
from loop_server.office_pages import download, to_you
from loop_server.questions import waiting
from loop_server.signin import make_sign_ins
from loop_server.skills import make_skills
from loop_server.traces import ITSELF, Traces
from loop_server.visits import Visitor
from loop_server.work import Work

EVENTS = "text/event-stream"


class NewRun(BaseModel):
    # So that nobody thinks that something was heeded that does not exist, such as a model.
    model_config = ConfigDict(extra="forbid")

    # Postgres text cannot hold a zero character.
    message: str = Field(min_length=1, max_length=100_000, pattern=r"^[^\x00]+$")
    # Leave out to start a new thread.
    thread_id: UUID | None = None
    # The name of an agent, for a new thread. Leave out for loop itself.
    agent: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[^\x00]+$")


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # As the item says what it is about, such as "order" and "o123".
    kind: str = Field(min_length=1, max_length=300)
    id: str = Field(min_length=1, max_length=300)


class Notice(BaseModel):
    """That something happened, for one work item or for all about a record."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=1_000)
    number: int | None = None
    about: Record | None = None


class Noted(BaseModel):
    # The open items that it was for. None is no mistake: nobody follows that record.
    work_items: list[int]


class RunView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    thread_id: UUID
    # Its name, or "loop".
    agent: str
    status: str
    message: str
    output: str | None
    error: str | None
    attempt: int
    created_at: datetime
    finished_at: datetime | None
    stop_requested: bool


class FileView(BaseModel):
    """A file that came with the answer. Download it from /runs/{run_id}/files/{id}."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    size: int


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


class AgentView(BaseModel):
    name: str
    owner: str | None
    tools: list[str]
    skills: list[str]
    # What starts it by itself, if anything does.
    starts_by: str | None
    paused: bool
    # Whether it can be sent a message now.
    takes_messages: bool


class ThreadView(BaseModel):
    """A conversation, as its newest run shows it."""

    thread_id: UUID
    run_id: UUID
    title: str
    agent: str
    person: str | None
    began: str
    status: str
    # Whether it waits for a person's yes. A run can also wait for an agent that it asked.
    needs_answer: bool
    created_at: datetime
    message: str
    output: str
    cost_usd: float


class ThreadPage(BaseModel):
    threads: list[ThreadView]
    # Send it as "before" to get the ones after these. None if there are no more.
    next: int | None


class QuestionView(BaseModel):
    """An action that waits for a yes. Decide with its run_id and id."""

    id: UUID
    run_id: UUID
    # Of the conversation that it came up in, and the run there. That run may have asked another.
    thread_id: UUID
    asked_in: UUID
    agent: str
    person: str | None
    question: str
    text: str
    created_at: datetime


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


@dataclass(frozen=True)
class Caller:
    # None for the key that sees every conversation. It belongs to nobody.
    person: str | None
    read_only: bool = False
    # What the person called the key, which says what program it is for.
    program: str | None = None


def create_app(settings: ApiSettings, models: Models | None = None) -> FastAPI:
    logging.getLogger("uvicorn.access").addFilter(WithoutQuery())
    pool = open_pool(settings.database_url)
    queue = RunQueue(pool)
    agents, traces, keys = CustomAgents(pool), Traces(pool), Keys(pool)
    bearer = HTTPBearer(auto_error=False)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with pool:
            yield

    async def authorize(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Caller:
        given = credentials.credentials.encode() if credentials else b""
        if secrets.compare_digest(given, settings.api_key.get_secret_value().encode()):
            return Caller(None)
        for person, key in settings.api_keys.items():
            if secrets.compare_digest(given, key.get_secret_value().encode()):
                return Caller(person)
        if credentials and (key := await keys.find(credentials.credentials)):
            return Caller(key.person, key.read_only, key.name)
        raise HTTPException(401, "Missing or wrong API key")

    async def may_change(caller: Annotated[Caller, Depends(authorize)]) -> Caller:
        if caller.read_only:
            raise HTTPException(403, "This key can only read")
        return caller

    async def reader(caller: Annotated[Caller, Depends(authorize)]) -> str | None:
        """Whose key it is, or None for the one that belongs to nobody."""
        return caller.person

    async def sender(caller: Annotated[Caller, Depends(may_change)]) -> str | None:
        """The same, for a request that a key for reading is not good for."""
        return caller.person

    Reader = Annotated[str | None, Depends(reader)]
    Sender = Annotated[str | None, Depends(sender)]

    async def visitor(person: Reader) -> Visitor:
        """For how loop is set up, where it counts who somebody is."""
        if person is None:
            raise HTTPException(403, "This needs the key of a person, not LOOP_API_KEY")
        role = await agents.roles.of(person)
        return Visitor(person, ZoneInfo("UTC"), is_admin=role == "admin")

    async def changer(person: Sender, visitor: Annotated[Visitor, Depends(visitor)]) -> Visitor:
        return visitor

    async def allowed(run_id: UUID, person: Reader) -> Run:
        run = await queue.get(run_id)
        # The same answer for both, so that it does not tell which ids exist.
        if run is None or (person and run.requested_by != person):
            raise HTTPException(404, "No such run")
        return run

    Allowed = Annotated[Run, Depends(allowed)]

    async def shown(runs: Sequence[Run]) -> list[RunView]:
        names = await agents.names([run.agent for run in runs])
        return [_run_view(run, names) for run in runs]

    async def show(run: Run) -> RunView:
        return (await shown([run]))[0]

    async def chosen(name: str, person: str | None) -> str:
        """The key of the agent with this name, if this person can send it a message."""
        if name == ITSELF:
            return "assistant"
        agent = await agents.named(name)
        if agent is None or not agent.is_shown_to(person):
            raise HTTPException(404, "No such agent")
        if agent.paused:
            raise HTTPException(409, "This agent is paused")
        if not can_be_asked(agent):
            raise HTTPException(409, f"This agent only starts by itself, with {agent.starts_by()}")
        return agent.key

    async def follow(run: Run, last_step: int = 0) -> StreamingResponse:
        names = await agents.names([run.agent])
        follower = Follower(
            queue,
            lambda run: _run_view(run, names),
            EventView.model_validate,
            ActionView.model_validate,
        )
        return StreamingResponse(
            follower.follow(run.id, last_step),
            media_type=EVENTS,
            # The second keeps nginx from collecting the answer before it passes it on.
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    app = FastAPI(title="loop", lifespan=lifespan)

    sign_ins = make_sign_ins(pool, settings)
    for service in sign_ins.mail if sign_ins else ():
        app.include_router(mail_router(settings, sign_ins, service))
    connections = make_connections(pool, settings, sign_ins)
    if sign_ins:
        app.include_router(connection_router(connections))
    desk = Desk(
        pool,
        settings,
        make_skills(settings, pool),
        models or Models(settings),
        make_knowledge(settings),
    )
    office = Office(desk, settings, connections)
    app.include_router(manage_router(desk, office, visitor, changer))

    @app.exception_handler(Refused)
    async def refused(_: Request, error: Refused) -> JSONResponse:
        return JSONResponse({"detail": to_you(str(error))}, 400)

    @app.exception_handler(DataError)
    async def unusable(_: Request, error: DataError) -> JSONResponse:
        """Such as a text with a zero character, which Postgres cannot hold."""
        return JSONResponse({"detail": "Something in this request cannot be used"}, 400)

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        async with pool.connection(timeout=5) as conn:
            await conn.execute("select 1")
        return {"status": "ok"}

    @app.get("/agents")
    async def list_agents(person: Reader) -> list[AgentView]:
        """Those that a message can be for, and those that work by themselves."""
        itself = AgentView(
            name=ITSELF,
            owner=None,
            tools=[],
            skills=[],
            starts_by=None,
            paused=False,
            takes_messages=True,
        )
        return [
            itself,
            *(
                AgentView(
                    name=one.name,
                    owner=one.owner,
                    tools=one.tools,
                    skills=one.skills,
                    starts_by=one.starts_by(),
                    paused=one.paused,
                    takes_messages=can_be_asked(one),
                )
                for one in await agents.all()
                if one.is_shown_to(person)
            ),
        ]

    @app.get("/waiting")
    async def list_waiting(person: Reader) -> list[QuestionView]:
        """All that waits for a yes, the oldest first."""
        return [
            QuestionView(
                id=one.id,
                run_id=one.run_id,
                thread_id=one.thread_id,
                asked_in=one.turn,
                agent=one.agent,
                person=one.person,
                question=one.question,
                text=one.text,
                created_at=one.at,
            )
            for one in await waiting(pool, person)
        ]

    @app.get("/threads")
    async def list_threads(
        person: Reader,
        show: Literal["all", "failed", "waiting"] = "all",
        agent: str | None = None,
        before: Annotated[int | None, Query(ge=0, lt=2**63)] = None,
    ) -> ThreadPage:
        """Conversations, the newest first, wherever they were begun."""
        # The key that sees everything counts like an admin, but is nobody.
        visitor = Visitor(person or "", ZoneInfo("UTC"), is_admin=person is None)
        try:
            turns, more = await traces.newest(visitor, show, agent, before)
        except QueryCanceled:
            raise HTTPException(503, "This took too long. Try another filter.") from None
        found = [
            ThreadView(
                thread_id=one.thread_id,
                run_id=one.id,
                title=one.title,
                agent=one.agent,
                person=one.person,
                began=one.began,
                status=one.status,
                needs_answer=one.waits,
                created_at=one.at,
                message=one.asked,
                output=one.answer,
                cost_usd=one.cost,
            )
            for one in turns
        ]
        return ThreadPage(threads=found, next=more)

    @app.post("/runs", status_code=202, response_model=RunView)
    async def create_run(
        body: NewRun,
        person: Sender,
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=200)] = None,
        accept: Annotated[str, Header()] = "",
    ) -> Any:
        """Queue a message. With "Accept: text/event-stream", the answer is what
        /runs/{run_id}/stream sends."""
        agent = None
        if body.thread_id:
            if person and not any(
                run.requested_by == person for run in await queue.list_thread(body.thread_id)
            ):
                raise HTTPException(404, "No such thread")
            # Not the general one, as the conversation could hold text that it must not act on.
            agent = await queue.agent_of(body.thread_id)
            if agent:
                name = (await agents.names([agent])).get(agent, agent)
                if body.agent and body.agent != name:
                    raise HTTPException(409, f"This thread belongs to the agent {name}")
                if paused := await agents.paused_name(agent):
                    raise HTTPException(409, f"The agent {paused} is paused")
        if agent is None and body.agent:
            agent = await chosen(body.agent, person)
        if person and idempotency_key:
            idempotency_key = f"{person}:{idempotency_key}"
        try:
            run = await queue.enqueue(
                *(body.message, body.thread_id, idempotency_key, person, agent or "assistant"),
                is_live=True,
            )
        except IdempotencyConflict:
            raise HTTPException(409, "Idempotency key was used for a different request") from None
        if EVENTS in accept:
            return await follow(run)
        return await show(run)

    @app.post("/work/notices", status_code=202)
    async def send_notice(
        body: Notice,
        caller: Annotated[Caller, Depends(may_change)],
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=200)] = None,
    ) -> Noted:
        """Say that something happened to a work item, or to the record it is about. An agent then
        looks at it. Send the same Idempotency-Key when you try again."""
        about = (body.about.kind, body.about.id) if body.about else None
        person = caller.person
        key = f"{person or ''}:{idempotency_key}" if idempotency_key else None
        return Noted(
            work_items=await Work(pool).notify(
                body.text,
                person,
                number=body.number,
                about=about,
                key=key,
                sender=caller.program,
            )
        )

    @app.get("/runs/{run_id}")
    async def read_run(run: Allowed) -> RunView:
        return await show(run)

    @app.get("/runs/{run_id}/stream", response_class=StreamingResponse)
    async def stream_run(
        run: Allowed,
        last_event_id: Annotated[int, Header(ge=0, lt=2**63)] = 0,
    ) -> Response:
        """What happens in the run, as server-sent events, with the answer while it is written.
        See Follower in live.py."""
        return await follow(run, last_event_id)

    @app.post("/runs/{run_id}/stop")
    async def stop_run(run: Allowed, _: Sender) -> RunView:
        return await show(await queue.stop(run.id))

    @app.get("/runs/{run_id}/actions")
    async def list_actions(run: Allowed) -> list[ActionView]:
        return [ActionView.model_validate(a) for a in await queue.list_actions(run.id)]

    @app.post("/runs/{run_id}/actions/{action_id}/decision")
    async def decide(run: Allowed, action_id: UUID, body: Decision, person: Sender) -> ActionView:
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

    async def files_of(run: Allowed) -> list[Given]:
        async with pool.connection() as conn:
            return (await files_with(conn, [run.id])).get(run.id, [])

    Files = Annotated[list[Given], Depends(files_of)]

    @app.get("/runs/{run_id}/files")
    async def list_files(files: Files) -> list[FileView]:
        """What the agent handed over with its answer, for people to download."""
        return [FileView.model_validate(one) for one in files]

    @app.get("/runs/{run_id}/files/{file_id}")
    async def read_file(file_id: UUID, files: Files) -> Response:
        for one in files:
            if one.id == file_id:
                async with pool.connection() as conn:
                    data = (await contents(conn, [one])).get(one.id)
                if data is not None:
                    return download(data, one.name)
        raise HTTPException(404, "No such file")

    @app.get("/runs/{run_id}/events")
    async def list_events(run: Allowed) -> list[EventView]:
        return [EventView.model_validate(e) for e in await queue.list_events(run.id)]

    @app.get("/threads/{thread_id}/runs")
    async def list_runs(thread_id: UUID, person: Reader) -> list[RunView]:
        return await shown(
            [
                run
                for run in await queue.list_thread(thread_id)
                if run.purpose is None and (person is None or run.requested_by == person)
            ]
        )

    return app


def _run_view(run: Run, names: Mapping[str, str]) -> RunView:
    return RunView.model_validate({**vars(run), "agent": names.get(run.agent, run.agent)})
