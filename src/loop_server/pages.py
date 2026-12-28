"""The pages that people open in a browser to see what loop did.

They are plain HTML without any script, and show text that strangers wrote, such as emails. So the
templates escape everything, and HEADERS allow nothing to be loaded or run.
"""

from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlencode
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, PackageLoader, StrictUndefined
from psycopg.errors import QueryCanceled
from psycopg_pool import AsyncConnectionPool

from loop_server.connect import HEADERS
from loop_server.traces import SHOWS, Traces
from loop_server.visits import OPEN_PATH, VISIT_DAYS, Visitor, Visits

LIST_PATH = "/pages/conversations"
COOKIE = "loop_visit"
SHOWN_AS = {"all": "All", "failed": "Failed", "waiting": "Waiting for a yes", "mine": "Mine"}


def pages_router(pool: AsyncConnectionPool, public_url: str, keep_days: int = 0) -> APIRouter:
    router = APIRouter(include_in_schema=False)
    visits, traces = Visits(pool), Traces(pool)
    templates = Environment(
        loader=PackageLoader("loop_server"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    templates.filters |= {"when": when, "took": took, "dollars": dollars}
    secure = public_url.startswith("https://")
    # Browsers take a name that begins like this only over https, and from this host alone.
    cookie = f"__Host-{COOKIE}" if secure else COOKIE

    def page(name: str, status: int = 200, visitor: Visitor | None = None, **values: Any):
        text = templates.get_template(name).render(visitor=visitor, **values)
        return HTMLResponse(text, status, HEADERS)

    def say(title: str, text: str, status: int, visitor: Visitor | None = None) -> Response:
        return page("note.html", status, visitor, title=title, text=text)

    def no_link() -> Response:
        text = 'This link has run out or was used already. Say "dashboard" to loop in Slack.'
        return say("This link does not work", text, 400)

    async def visitor_of(request: Request) -> Visitor | None:
        secret = request.cookies.get(cookie)
        return await visits.visitor(secret) if secret else None

    def signed_out() -> Response:
        text = 'Say "dashboard" to loop in Slack, and it sends you a link that lets you in.'
        return say("You are not signed in", text, 401)

    @router.get("/pages")
    async def start() -> Response:
        return RedirectResponse(LIST_PATH, 303, HEADERS)

    # Only shows whose link it is. Programs that look into links would use it up otherwise.
    @router.get(OPEN_PATH)
    async def ask(link: str = "") -> Response:
        person = await visits.whose_link(link)
        if person is None:
            return no_link()
        return page("open.html", person=person, link=link)

    @router.post(OPEN_PATH)
    async def enter(request: Request) -> Response:
        given = parse_qs((await request.body()).decode(errors="replace"))
        secret = await visits.begin(given.get("link", [""])[0])
        if secret is None:
            return no_link()
        response = RedirectResponse(LIST_PATH, 303, HEADERS)
        # "lax", as people also come here from links in Slack.
        response.set_cookie(
            cookie, secret, VISIT_DAYS * 86_400, secure=secure, httponly=True, samesite="lax"
        )
        return response

    @router.post("/pages/leave")
    async def leave(request: Request) -> Response:
        if secret := request.cookies.get(cookie):
            await visits.end(secret)
        response = say("You are signed out", 'Say "dashboard" to loop in Slack to come back.', 200)
        response.delete_cookie(cookie, secure=secure, httponly=True, samesite="lax")
        return response

    @router.get(LIST_PATH)
    async def conversations(
        request: Request, show: str = "all", agent: str = "", before: str = ""
    ) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out()
        show = show if show in SHOWS else "all"
        # The largest that Postgres can compare it with.
        start = int(before) if before.isdecimal() and len(before) < 19 else None
        try:
            turns, more = await traces.newest(visitor, show, agent or None, start)
        except QueryCanceled:
            text = "That is too much to go through. Try it with another filter."
            return say("This took too long", text, 503, visitor)

        def link(**changed: Any) -> str:
            query = {"show": show, "agent": agent, **changed}
            query = {name: one for name, one in query.items() if one and one != "all"}
            return f"{LIST_PATH}?{urlencode(query)}" if query else LIST_PATH

        shows = {one: text for one, text in SHOWN_AS.items() if one != "mine" or visitor.is_admin}
        return page(
            "conversations.html",
            visitor=visitor,
            turns=turns,
            agents=await traces.agents(visitor),
            agent=agent,
            show=show,
            shows=[(text, link(show=one), one == show) for one, text in shows.items()],
            more=link(before=more) if more else None,
            newest=link() if start else None,
            keep_days=keep_days,
        )

    @router.get(f"{LIST_PATH}/{{thread}}")
    async def conversation(
        request: Request, thread: str, run: str = "", step: str = ""
    ) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out()
        found = _uuid(thread)
        try:
            trace = await traces.read(visitor, found, _uuid(run)) if found else None
        except QueryCanceled:
            return say("This took too long", "Try again a little later.", 503, visitor)
        if trace is None:
            # The same for both, so that it does not tell which ones exist.
            text = "There is no such conversation, or it is not yours to see."
            return say("Not found", text, 404, visitor)
        # What needs a look comes first.
        chosen = next(
            (i for i, one in enumerate(trace.steps) if one.failed or one.kind == "wait"), 0
        )
        if step.isdecimal() and len(step) < 6 and int(step) < len(trace.steps):
            chosen = int(step)
        return page(
            "conversation.html",
            visitor=visitor,
            trace=trace,
            turn=trace.chosen,
            chosen=chosen,
            here=f"{LIST_PATH}/{found}",
        )

    return router


def _uuid(text: str) -> UUID | None:
    try:
        return UUID(text)
    except ValueError:
        return None


def when(at: datetime, visitor: Visitor) -> str:
    """On the clocks of whoever looks."""
    there = at.astimezone(visitor.timezone)
    today = datetime.now(visitor.timezone).date()
    if there.date() == today:
        return f"Today {there:%H:%M}"
    return f"{there:%a %d %b %H:%M}" if there.year == today.year else f"{there:%d %b %Y}"


def took(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f} s"
    if seconds < 3600:
        return f"{seconds // 60:.0f} min {seconds % 60:.0f} s"
    if seconds < 86_400:
        return f"{seconds // 3600:.0f} h {seconds % 3600 // 60:.0f} min"
    return f"{seconds // 86_400:.0f} d {seconds % 86_400 // 3600:.0f} h"


def dollars(amount: float) -> str:
    return f"${amount:.3f}" if 0 < amount < 0.1 else f"${amount:.2f}"
