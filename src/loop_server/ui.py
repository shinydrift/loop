"""loop's web application: what loop did and its agents, for people to see in a browser.

It runs as a part of its own, at an address of its own, and people sign in with Google. The pages
show text that strangers wrote, such as emails. So views.py names all that a browser gets, React
escapes it, and the headers in shell.py let nothing run that is not from here.
"""

import base64
import logging
import secrets
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from psycopg.errors import QueryCanceled

from loop_server import (
    agent_pages,
    eval_pages,
    goal_pages,
    improve_pages,
    office_pages,
    personal_pages,
    shell,
    work_pages,
)
from loop_server.config import LOCAL_HOSTS, UiSettings
from loop_server.connect import HEADERS, WithoutQuery
from loop_server.connections import make_connections
from loop_server.custom import Refused
from loop_server.db import RunQueue, open_pool
from loop_server.desk import Desk
from loop_server.forms import first, reader
from loop_server.google import GoogleIdentity, GoogleRefused
from loop_server.health import ITS_UPKEEP, RANGES, Watch
from loop_server.knowledge import make_knowledge
from loop_server.models import Models
from loop_server.office import Office
from loop_server.personal import Personal
from loop_server.shell import PageResponse
from loop_server.signin import SignIns, make_sign_ins
from loop_server.skills import make_skills
from loop_server.traces import SHOWS, Traces
from loop_server.views import payload
from loop_server.visits import VISIT_DAYS, Visitor, Visits
from loop_server.work import Work

log = logging.getLogger(__name__)

HEALTH = "/health"
# The first page after signing in.
LIST_PATH = "/conversations"
# Where Google sends people back to.
RETURN_PATH = "/signed-in"
SIGN_IN_SECONDS = 600
SHOWN_AS = {
    "all": "All",
    "failed": "Failed",
    "waiting": "Waiting for a yes",
    "mine": "Mine",
    "background": "In the background",
}


def create_ui(
    settings: UiSettings,
    google: GoogleIdentity | None = None,
    models: Models | None = None,
    sign_ins: SignIns | None = None,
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
    sign_ins = sign_ins or make_sign_ins(pool, settings)
    connections = make_connections(pool, settings, sign_ins)
    office = Office(desk, settings, connections)
    personal = Personal(pool, desk.agents, sign_ins, connections)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with pool:
            yield
            personal.close()

    # Nobody calls this from a program, so it does not describe itself.
    app = FastAPI(title="loop", lifespan=lifespan, openapi_url=None)
    shell.add(app)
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
        return PageResponse(payload(name, visitor, values), status)

    def say(title: str, text: str, status: int, visitor: Visitor | None = None) -> Response:
        return page("note", status, visitor, title=title, text=text)

    def ask_in(text: str, status: int, then: str = "") -> Response:
        link = f"/sign-in?{urlencode({'then': then})}" if then else "/sign-in"
        return page("sign_in", status, text=text, link=link)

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
        return RedirectResponse(LIST_PATH, 303, HEADERS)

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

    sent = reader(page, visitor_of, signed_out)

    @app.get(HEALTH)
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
            "health",
            visitor=visitor,
            health=found,
            ranges=RANGES,
            days=chosen,
            agents=[*names, ITS_UPKEEP] if visitor.is_admin else names,
            agent=agent,
            subjects=await watch.limits.subjects(visitor.person),
        )

    @app.post(HEALTH)
    async def set_limit(request: Request, days: str = "7", agent: str = "") -> Response:
        """The query is what the page shows, to go back to."""
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        try:
            if id := first(form, "remove"):
                if (id := _uuid(id)) is None:
                    raise Refused("There is no such limit.")
                await watch.limits.remove(visitor.person, id)
            else:
                values = (first(form, name) for name in ("for", "measure", "target"))
                await watch.limits.put(visitor.person, *values)
        except Refused as error:
            return say("That did not work", str(error), 400, visitor)
        query = urlencode({"days": days, "agent": agent})
        return RedirectResponse(f"{HEALTH}?{query}", 303, HEADERS)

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
            "conversations",
            visitor=visitor,
            turns=turns,
            agents=await traces.agents(visitor),
            agent=agent,
            show=show,
            shows=list(shows.items()),
            more=link(before=more) if more else None,
            newest=link() if start else None,
            keep_days=settings.keep_days,
        )

    @app.get(f"{LIST_PATH}/{{thread}}")
    async def conversation(request: Request, thread: str, run: str = "") -> Response:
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
        return page(
            "conversation",
            visitor=visitor,
            trace=trace,
            marked=await tests.bad.marked(visitor.person, found),
            testable=[one.name for one in await tests.tested(visitor)],
        )

    @app.get("/files/{file}")
    async def given_file(request: Request, file: str) -> Response:
        """One that an agent handed over with its answer."""
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        found = await traces.file(visitor, id) if (id := _uuid(file)) else None
        if found is None:
            text = "There is no such file, or it is not yours to see."
            return say("Not found", text, 404, visitor)
        return office_pages.download(found[1], found[0])

    @app.post(f"{LIST_PATH}/{{thread}}")
    async def stop(request: Request, thread: str) -> Response:
        """As with "stop" in Slack: all that runs in a conversation, by anyone who can see it."""
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        found, run = _uuid(thread), _uuid(first(form, "run"))
        trace = await traces.read(visitor, found, run) if found else None
        if trace is None:
            return say("Not found", "There is no such conversation.", 404, visitor)
        if not await RunQueue(pool).stop_thread(found):
            return say("Nothing to stop", "Nothing is running here any more.", 400, visitor)
        return RedirectResponse(f"{LIST_PATH}/{found}?run={trace.chosen.id}", 303, HEADERS)

    tests = eval_pages.Tests(desk)
    agent_pages.add(app, desk, page, visitor_of, signed_out, tests)
    eval_pages.add(app, tests, traces, page, visitor_of, signed_out)
    goal_pages.add(app, watch.goals, settings, page, visitor_of, signed_out)
    work_pages.add(app, Work(pool), page, visitor_of, signed_out)
    improve_pages.add(app, pool, page, visitor_of, signed_out)
    office_pages.add(app, office, personal, page, visitor_of, signed_out)
    personal_pages.add(app, office, personal, page, visitor_of, signed_out)

    return app


def _own_path(path: str) -> str:
    """Where to go after signing in. Never to another site."""
    pages = LIST_PATH, agent_pages.PATH, goal_pages.PATH, *improve_pages.PATHS
    pages += (eval_pages.PATH, work_pages.PATH)
    pages += (*office_pages.PATHS, *personal_pages.PATHS)
    begins = f"{HEALTH}?", *(f"{one}{sign}" for one in pages for sign in "/?")
    is_own = path in (HEALTH, *pages) or path.startswith(begins) and len(path) < 1_000
    return path if is_own else LIST_PATH


def _uuid(text: str) -> UUID | None:
    try:
        return UUID(text)
    except ValueError:
        return None
