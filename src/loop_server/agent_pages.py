"""The pages of the web application on which people see and change agents.

Each form carries the key of the person's visit, so that no other site can send one for them.
"""

import secrets
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from loop_server.connect import HEADERS
from loop_server.custom import CustomAgent, Refused
from loop_server.desk import DAYS, Desk
from loop_server.visits import Visitor

PATH = "/agents"
TEMPLATES = ("agents.html", "agent.html", "review.html")
# More than all that an agent can be made of.
MAX_FORM_BYTES = 100_000
TABS = {"setup": "Setup", "versions": "Versions", "knows": "What it knows"}

type Form = dict[str, list[str]]


def add(
    app: FastAPI,
    desk: Desk,
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
) -> None:
    def refused(visitor: Visitor, error: Refused, status: int = 404) -> Response:
        return page("note.html", status, visitor, title="That did not work", text=str(error))

    async def list_page(visitor: Visitor, status: int = 200, **filled_in: str) -> Response:
        rows = await desk.rows(visitor)
        return page(
            "agents.html",
            status,
            visitor,
            team=[row for row in rows if row.agent and not row.agent.built_in],
            built_in=[row for row in rows if not row.agent or row.agent.built_in],
            can_add=await desk.can_add(visitor),
            name=filled_in.get("name", ""),
            instructions=filled_in.get("instructions", ""),
            problem=filled_in.get("problem", ""),
        )

    async def agent_page(
        visitor: Visitor,
        agent: CustomAgent,
        tab: str = "setup",
        problem: str = "",
        form: Form | None = None,
        text: str = "",
    ) -> Response:
        return page(
            "agent.html",
            400 if problem else 200,
            visitor,
            one=await desk.page(visitor, agent, form),
            tab=tab,
            tabs=TABS,
            all_days=DAYS,
            problem=problem,
            text=text,
        )

    @app.get(PATH)
    async def agents(request: Request) -> Response:
        visitor = await visitor_of(request)
        return await list_page(visitor) if visitor else signed_out(request)

    @app.get(f"{PATH}/{{name}}")
    async def agent(request: Request, name: str, tab: str = "setup") -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            found = await desk.find(visitor, name)
        except Refused as error:
            return refused(visitor, error)
        return await agent_page(visitor, found, tab if tab in TABS else "setup")

    async def sent(request: Request) -> tuple[Visitor, Form] | Response:
        """Who sent a form, and what is in it."""
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        form = await _read(request)
        if form is None:
            return refused(visitor, Refused("That is too much text."), 413)
        key = _first(form, "key")
        if not visitor.form_key or not secrets.compare_digest(key.encode(), _key(visitor)):
            text = "This page is from an earlier visit. Go back, load it again and try once more."
            return refused(visitor, Refused(text), 403)
        return visitor, form

    @app.post(PATH)
    async def add_agent(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        name, instructions = _first(form, "name").strip(), _first(form, "instructions")
        try:
            made = await desk.add(visitor, name, instructions)
        except Refused as error:
            return await list_page(
                visitor, 400, name=name, instructions=instructions, problem=str(error)
            )
        return RedirectResponse(f"{PATH}/{made.name}", 303, HEADERS)

    @app.post(f"{PATH}/{{name}}")
    async def change_agent(request: Request, name: str) -> Response:
        """One address for all changes, with the kind of change in the form. What needs another look
        is only shown at first, and made once the same form comes back with "sure"."""
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        try:
            found = await desk.find(visitor, name)
        except Refused as error:
            return refused(visitor, error)
        change = CHANGES.get(_first(form, "do"))
        if change is None:
            return refused(visitor, Refused("There is no such change."), 400)
        tab, make = change
        if "edit" in form:
            return await agent_page(visitor, found, tab, form=form)
        try:
            review = await make(desk, visitor, found, form)
        except Refused as error:
            kept, text = form if tab == "setup" and "instructions" in form else None, ""
            if tab == "knows":
                text = _first(form, "text")
            return await agent_page(visitor, found, tab, str(error), kept, text)
        if review is None:
            if _first(form, "back") == "list" or _first(form, "do") == "remove":
                return RedirectResponse(PATH, 303, HEADERS)
            query = "" if tab == "setup" else f"?tab={tab}"
            return RedirectResponse(f"{PATH}/{found.name}{query}", 303, HEADERS)
        left = [(key, one) for key, some in form.items() if key != "sure" for one in some]
        return page("review.html", 200, visitor, name=found.name, review=review, form=left, tab=tab)


async def _setup(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    if "sure" not in form:
        return await desk.review_setup(visitor, agent, form)
    await desk.save_setup(visitor, agent, form)


async def _model(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    model = _first(form, "model")
    if "sure" not in form:
        review, seen = await desk.review_model(visitor, agent, model)
        form["seen"] = [seen]
        return review
    await desk.set_model(visitor, agent, model, _first(form, "seen"))


async def _restore(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    number = _first(form, "number")
    number = int(number) if number.isdecimal() and len(number) < 9 else 0
    if "sure" not in form:
        return await desk.review_restore(visitor, agent, number)
    await desk.restore(visitor, agent, number, _first(form, "version"))


async def _remove(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    if "sure" not in form:
        return await desk.review_remove(visitor, agent)
    await desk.remove(visitor, agent)


async def _pause(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    # Pressed twice, it is still what they wanted.
    if agent.paused != (pause := _first(form, "do") == "pause"):
        await desk.pause(visitor, agent, pause)


async def _teach(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    await desk.teach(visitor, agent, _first(form, "text"))


async def _unteach(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    await desk.unteach(visitor, agent, _first(form, "text"))


# By what the form says, the part of the page that it is on, and what makes it. That returns what
# to look at first, or nothing once it is done.
CHANGES = {
    "setup": ("setup", _setup),
    "model": ("setup", _model),
    "remove": ("setup", _remove),
    "pause": ("setup", _pause),
    "resume": ("setup", _pause),
    "restore": ("versions", _restore),
    "teach": ("knows", _teach),
    "unteach": ("knows", _unteach),
}


async def _read(request: Request) -> Form | None:
    """None if it is too long or not a form."""
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > MAX_FORM_BYTES:
            return None
    try:
        form = parse_qs(body.decode(), keep_blank_values=True, max_num_fields=1_000)
    except ValueError:
        return None
    # Browsers send each line of a text with the line ends of Windows.
    return {name: [one.replace("\r\n", "\n") for one in some] for name, some in form.items()}


def _first(form: Form, name: str) -> str:
    return form[name][0] if form.get(name) else ""


def _key(visitor: Visitor) -> bytes:
    return visitor.form_key.encode()
