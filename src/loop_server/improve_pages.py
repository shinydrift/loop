"""The pages of the web application on how agents get better: what loop suggests, and how the agents
did on the practice cases."""

import asyncio
from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from psycopg_pool import AsyncConnectionPool

from loop_server import forms
from loop_server.connect import HEADERS
from loop_server.scores import Scores, case_names
from loop_server.suggestions import DAYS, decide, findings, made_for
from loop_server.visits import Visitor

SUGGESTIONS, EVALS = "/suggestions", "/evals"
PATHS = (SUGGESTIONS, EVALS)


def add(
    app: FastAPI,
    pool: AsyncConnectionPool,
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
) -> None:
    scores = Scores(pool)

    def note(visitor: Visitor, title: str, text: str, status: int) -> Response:
        return page("note", status, visitor, title=title, text=text)

    @app.get(SUGGESTIONS)
    async def suggestions(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        made = await made_for(pool, visitor.person)
        return page(
            "suggestions",
            visitor=visitor,
            waiting=[one for one in made if one.status == "waiting"],
            decided=[one for one in made if one.status != "waiting"],
            findings=await findings(pool) if visitor.is_admin else [],
            days=DAYS,
        )

    @app.post(SUGGESTIONS)
    async def answer(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            form = await forms.read(request, visitor)
            id = UUID(forms.first(form, "id"))
        except forms.BadForm as error:
            return note(visitor, "That did not work", str(error), error.status)
        except ValueError:
            return note(visitor, "Not found", "There is no such suggestion.", 404)
        answer = forms.first(form, "answer")
        if answer not in ("approve", "decline"):
            return note(visitor, "That did not work", "Say yes or no to it.", 400)
        # As with the button in Slack. A worker saves it, and the message there follows.
        if not await decide(pool, id, visitor.person, answer == "approve"):
            return note(visitor, "Not found", "There is no such suggestion for you.", 404)
        return RedirectResponse(SUGGESTIONS, 303, HEADERS)

    @app.get(EVALS)
    async def evals(request: Request, run: str = "") -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        if not visitor.is_admin:
            return note(visitor, "Only for admins", "Results can quote real emails.", 403)
        runs, standings = await scores.runs(), await scores.standings()
        chosen = next((one for one in runs if str(one.id) == run), runs[0] if runs else None)
        there = await asyncio.to_thread(case_names)
        return page(
            "evals",
            visitor=visitor,
            runs=runs,
            standings=standings,
            chosen=chosen,
            results=await scores.results(chosen.id) if chosen else [],
            cases=there,
        )
