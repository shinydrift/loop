"""loop's web application: what loop did and its agents, for people to see in a browser.

It runs as a part of its own, at an address of its own, and people sign in with Google. The pages
are plain HTML without any script, and show text that strangers wrote, such as emails. So the
templates escape everything, and HEADERS allow nothing to be loaded or run.
"""

import base64
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, PackageLoader, StrictUndefined
from psycopg.errors import QueryCanceled

from loop_server import agent_pages, goal_pages, improve_pages
from loop_server.config import LOCAL_HOSTS, UiSettings
from loop_server.connect import HEADERS, WithoutQuery
from loop_server.db import open_pool
from loop_server.desk import Desk
from loop_server.google import GoogleIdentity, GoogleRefused
from loop_server.health import ITS_UPKEEP, RANGES, Watch
from loop_server.knowledge import make_knowledge
from loop_server.models import Models
from loop_server.skills import make_skills
from loop_server.suggestions import SUGGESTED
from loop_server.traces import SHOWS, Traces
from loop_server.visits import VISIT_DAYS, Visitor, Visits
from loop_server.wording import show_hidden

log = logging.getLogger(__name__)

HOME = "/health"
LIST_PATH = "/conversations"
# Where Google sends people back to.
RETURN_PATH = "/signed-in"
SIGN_IN_SECONDS = 600
SECTIONS = {"health.html": HOME, "goals.html": goal_pages.PATH} | improve_pages.SECTIONS
SECTIONS |= dict.fromkeys(agent_pages.TEMPLATES, agent_pages.PATH)
SHOWN_AS = {"all": "All", "failed": "Failed", "waiting": "Waiting for a yes", "mine": "Mine"}


def create_ui(
    settings: UiSettings, google: GoogleIdentity | None = None, models: Models | None = None
) -> FastAPI:
    logging.getLogger("uvicorn.access").addFilter(WithoutQuery())
    pool = open_pool(settings.database_url)
    ui_url = settings.ui_url
    google = google or GoogleIdentity(settings, ui_url + RETURN_PATH)
    visits, traces, watch = Visits(pool), Traces(pool), Watch(pool, settings)
    desk = Desk(
        pool,
        settings,
        make_skills(settings, pool),
        models or Models(settings),
        make_knowledge(settings),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with pool:
            yield

    # Nobody calls this from a program, so it does not describe itself.
    app = FastAPI(title="loop", lifespan=lifespan, openapi_url=None)
    templates = Environment(
        loader=PackageLoader("loop_server"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    templates.filters |= {"when": when, "took": took, "dollars": dollars}
    templates.filters |= {"show_hidden": show_hidden}
    templates.globals["SUGGESTED"] = SUGGESTED
    # Browsers take names that begin with __Host- only over https, and from this host alone. "lax",
    # as people also come here from links elsewhere, and from Google.
    secure = ui_url.startswith("https://")
    visit_cookie, sign_in_cookie = (
        f"{'__Host-' if secure else ''}loop_{name}" for name in ("visit", "sign_in")
    )
    kept = {"secure": secure, "httponly": True, "samesite": "lax"}

    def page(
        name: str, /, status: int = 200, visitor: Visitor | None = None, **values: Any
    ) -> Response:
        section = SECTIONS.get(name, LIST_PATH)
        text = templates.get_template(name).render(visitor=visitor, section=section, **values)
        return HTMLResponse(text, status, HEADERS)

    def say(title: str, text: str, status: int, visitor: Visitor | None = None) -> Response:
        return page("note.html", status, visitor, title=title, text=text)

    def ask_in(text: str, status: int, then: str = "") -> Response:
        link = f"/sign-in?{urlencode({'then': then})}" if then else "/sign-in"
        return page("sign_in.html", status, text=text, link=link)

    async def visitor_of(request: Request) -> Visitor | None:
        secret = request.cookies.get(visit_cookie)
        return await visits.visitor(secret) if secret else None

    def signed_out(request: Request) -> Response:
        path, query = request.url.path, request.url.query
        return ask_in(
            "Sign in to see loop and its agents.", 401, f"{path}?{query}" if query else path
        )

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        async with pool.connection(timeout=5) as conn:
            await conn.execute("select 1")
        return {"status": "ok"}

    @app.get("/")
    async def start() -> Response:
        return RedirectResponse(HOME, 303, HEADERS)

    @app.get("/sign-in")
    async def sign_in(request: Request, then: str = "") -> Response:
        # Google sends people back to the one address, and the cookie is only for this one.
        if (host := request.url.hostname) in LOCAL_HOSTS and host != urlsplit(ui_url).hostname:
            return RedirectResponse(f"{ui_url}/sign-in?{urlencode({'then': then})}", 303, HEADERS)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        response = RedirectResponse(google.link(state, verifier), 303, HEADERS)
        # Only the browser that began can finish. Else someone could have another person's browser
        # signed in as themselves.
        packed = base64.urlsafe_b64encode(_own_path(then).encode()).decode().rstrip("=")
        value = f"{state}.{verifier}.{packed}"
        response.set_cookie(sign_in_cookie, value, SIGN_IN_SECONDS, **kept)
        return response

    @app.get(RETURN_PATH)
    async def signed_in(request: Request, state: str = "", code: str = "") -> Response:
        response = await finish(request.cookies.get(sign_in_cookie, ""), state, code)
        response.delete_cookie(sign_in_cookie, **kept)
        return response

    async def finish(begun: str, state: str, code: str) -> Response:
        parts = begun.split(".")
        if len(parts) != 3 or not secrets.compare_digest(parts[0].encode(), state.encode()):
            return ask_in("That took too long, or began in another browser. Try again.", 400)
        if not code:
            return ask_in("Google did not sign you in. Try again.", 400)
        try:
            person = await google.person(code, parts[1])
        except GoogleRefused as error:
            return ask_in(f"{error}.", 403)
        except Exception:
            log.exception("could not finish a sign-in")
            return ask_in("Something went wrong with the sign-in. Try again.", 502)
        secret = await visits.begin(person)
        if secret is None:
            return ask_in(
                f"loop does not know {person}. Use the address that you have in Slack, and send "
                "loop a message there first, or ask an admin for a role.",
                403,
            )
        try:
            then = base64.urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4)).decode()
        except ValueError:
            then = ""
        response = RedirectResponse(_own_path(then), 303, HEADERS)
        response.set_cookie(visit_cookie, secret, VISIT_DAYS * 86_400, **kept)
        return response

    @app.post("/sign-out")
    async def sign_out(request: Request) -> Response:
        if secret := request.cookies.get(visit_cookie):
            await visits.end(secret)
        response = ask_in("You are signed out.", 200)
        response.delete_cookie(visit_cookie, **kept)
        return response

    @app.get(HOME)
    async def health_page(request: Request, days: str = "7", agent: str = "") -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        chosen = next((one for one in RANGES if str(one) == days), 7)
        try:
            found = await watch.look(visitor, chosen, agent or None)
        except QueryCanceled:
            return say("This took too long", "Try it with fewer days.", 503, visitor)
        names = await traces.agents(visitor)
        return page(
            "health.html",
            visitor=visitor,
            health=found,
            ranges=RANGES,
            days=chosen,
            agents=[*names, ITS_UPKEEP] if visitor.is_admin else names,
            agent=agent,
        )

    @app.get(LIST_PATH)
    async def conversations(
        request: Request, show: str = "all", agent: str = "", before: str = ""
    ) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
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
            keep_days=settings.keep_days,
        )

    @app.get(f"{LIST_PATH}/{{thread}}")
    async def conversation(
        request: Request, thread: str, run: str = "", step: str = ""
    ) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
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

    agent_pages.add(app, desk, page, visitor_of, signed_out)
    goal_pages.add(app, watch.goals, settings, page, visitor_of, signed_out)
    improve_pages.add(app, pool, page, visitor_of, signed_out)

    return app


def _own_path(path: str) -> str:
    """Where to go after signing in. Never to another site."""
    pages = LIST_PATH, agent_pages.PATH, goal_pages.PATH, *improve_pages.SECTIONS.values()
    begins = f"{HOME}?", *(f"{one}{sign}" for one in pages for sign in "/?")
    is_own = path in pages or path.startswith(begins) and len(path) < 1_000
    return path if is_own else HOME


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
