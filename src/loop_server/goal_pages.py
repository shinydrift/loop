"""The pages of the web application on goals: all of them, and one with the agents that have it."""

from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from psycopg.errors import QueryCanceled

from loop_server.config import Settings
from loop_server.connect import HEADERS
from loop_server.custom import Refused
from loop_server.forms import first, reader
from loop_server.goals import ENOUGH, Goals
from loop_server.visits import Visitor

PATH = "/goals"


def add(
    app: FastAPI,
    goals: Goals,
    settings: Settings,
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
) -> None:
    def refused(visitor: Visitor, error: Refused, status: int = 404) -> Response:
        return page("note", status, visitor, title="That did not work", text=str(error))

    async def show(visitor: Visitor, name: str, **values) -> Response:
        try:
            standings = await goals.look(visitor.person)
        except QueryCanceled:
            text = "Try again a little later."
            return page("note", 503, visitor, title="This took too long", text=text)
        return page(
            name,
            visitor=visitor,
            standings=standings,
            subjects=await goals.subjects(visitor.person),
            most_usd=settings.max_goal_usd,
            enough=ENOUGH,
            **values,
        )

    @app.get(PATH)
    async def goals_page(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        return await show(visitor, "goals", shown=await goals.seen(visitor.person))

    @app.get(f"{PATH}/{{id}}")
    async def goal_page(request: Request, id: str) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        for one in await goals.seen(visitor.person):
            if str(one.goal.id) == id:
                return await show(visitor, "goal", one=one)
        return refused(visitor, Refused("There is no such goal, or it is not yours to see."))

    sent = reader(page, visitor_of, signed_out)

    @app.post(PATH)
    async def change(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        person, do = visitor.person, first(form, "do")
        try:
            if do == "add":
                await goals.add(person, first(form, "text"), form.get("agent", []))
                return RedirectResponse(PATH, 303, HEADERS)
            id = _uuid(first(form, "id"))
            if do == "change":
                await goals.change(person, id, first(form, "text"))
            elif do == "give":
                await goals.give_to(person, id, form.get("agent", []), form.get("shown", []))
            elif do == "remove":
                await goals.remove(person, id)
                return RedirectResponse(PATH, 303, HEADERS)
            else:
                raise Refused("There is no such change.")
        except Refused as error:
            return refused(visitor, error, 400)
        return RedirectResponse(f"{PATH}/{id}", 303, HEADERS)


def _uuid(text: str) -> UUID:
    try:
        return UUID(text)
    except ValueError:
        raise Refused("There is no such goal.") from None
