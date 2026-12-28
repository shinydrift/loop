"""The pages of the web application on how agents work together and get better: what they ask each
other, what loop suggests, and how the agents did on the practice cases."""

import asyncio
from collections.abc import Awaitable, Callable
from urllib.parse import urlencode
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from psycopg.errors import QueryCanceled
from psycopg_pool import AsyncConnectionPool

from loop_server import forms
from loop_server.between import DAYS, Between
from loop_server.connect import HEADERS
from loop_server.scores import Scores, case_names
from loop_server.suggestions import DAYS as DAYS_TO_ANSWER
from loop_server.suggestions import decide, findings, made_for
from loop_server.traces import ITSELF, Traces
from loop_server.visits import Visitor

BETWEEN, SUGGESTIONS, EVALS = "/between", "/suggestions", "/evals"
SECTIONS = {"between.html": BETWEEN, "suggestions.html": SUGGESTIONS, "evals.html": EVALS}


def add(
    app: FastAPI,
    pool: AsyncConnectionPool,
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
) -> None:
    between, traces, scores = Between(pool), Traces(pool), Scores(pool)

    def note(visitor: Visitor, title: str, text: str, status: int) -> Response:
        return page("note.html", status, visitor, title=title, text=text)

    @app.get(BETWEEN)
    async def between_agents(request: Request, agent: str = "", before: str = "") -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        start = int(before) if before.isdecimal() and len(before) < 19 else None
        try:
            pairs, asked, more = await between.look(visitor, agent or None, start)
        except QueryCanceled:
            return note(visitor, "This took too long", "Try it with one agent.", 503)
        newest = f"{BETWEEN}?{urlencode({'agent': agent})}" if agent else BETWEEN
        older = {"agent": agent, "before": more} if agent else {"before": more}
        return page(
            "between.html",
            visitor=visitor,
            pairs=pairs,
            asked=asked,
            days=DAYS,
            agent=agent,
            agents=[name for name in await traces.agents(visitor) if name != ITSELF],
            more=f"{BETWEEN}?{urlencode(older)}" if more else None,
            newest=newest if start else None,
        )

    @app.get(SUGGESTIONS)
    async def suggestions(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        made = await made_for(pool, visitor.person)
        return page(
            "suggestions.html",
            visitor=visitor,
            waiting=[one for one in made if one.status == "waiting"],
            decided=[one for one in made if one.status != "waiting"],
            findings=await findings(pool) if visitor.is_admin else [],
            days=DAYS_TO_ANSWER,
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
            "evals.html",
            visitor=visitor,
            runs=runs,
            standings=standings,
            chosen=chosen,
            results=await scores.results(chosen.id) if chosen else [],
            cases=there,
        )
