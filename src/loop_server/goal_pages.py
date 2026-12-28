"""The page of the web application on what agents are meant to achieve."""

from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from psycopg.errors import QueryCanceled

from loop_server import forms
from loop_server.config import Settings
from loop_server.connect import HEADERS
from loop_server.custom import Refused
from loop_server.goals import MEASURES, READ, Goals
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
    async def show(visitor: Visitor, problem: str = "", form: forms.Form | None = None) -> Response:
        filled_in = {
            name: forms.first(form or {}, name) for name in ("agent", "measure", "target", "text")
        }
        try:
            standings = await goals.look(visitor.person)
        except QueryCanceled:
            text = "Try again a little later."
            return page("note.html", 503, visitor, title="This took too long", text=text)
        return page(
            "goals.html",
            400 if problem else 200,
            visitor,
            standings=standings,
            subjects=await goals.subjects(visitor.person),
            measures={name: label for name, (label, _) in MEASURES.items()},
            most_usd=settings.max_goal_usd,
            problem=problem,
            **filled_in,
        )

    @app.get(PATH)
    async def goals_page(request: Request) -> Response:
        visitor = await visitor_of(request)
        return await show(visitor) if visitor else signed_out(request)

    @app.post(PATH)
    async def change(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            form = await forms.read(request, visitor)
        except forms.BadForm as error:
            title = "That did not work"
            return page("note.html", error.status, visitor, title=title, text=str(error))
        try:
            if id := forms.first(form, "remove"):
                await goals.remove(visitor.person, UUID(id))
            else:
                measure = forms.first(form, "measure")
                if measure == READ and not settings.max_goal_usd:
                    raise Refused("Reading answers is turned off on this server.")
                values = (forms.first(form, name) for name in ("target", "text"))
                await goals.add(visitor.person, forms.first(form, "agent"), measure, *values)
        except Refused as error:
            return await show(visitor, str(error), form)
        except ValueError:
            return await show(visitor, "There is no such goal.")
        return RedirectResponse(PATH, 303, HEADERS)
