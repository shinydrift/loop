"""The pages of the web application on what is the same for the whole team. See office.py."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from loop_server.connect import HEADERS
from loop_server.custom import Refused
from loop_server.forms import BadForm, Form, first, read_upload, reader
from loop_server.keys import Keys
from loop_server.office import MAY, Office
from loop_server.personal import Personal, shown_code
from loop_server.skills import BadSkill, package, unzip
from loop_server.traces import ITSELF
from loop_server.tuning import LIMITS
from loop_server.visits import Visitor

SKILLS, PEOPLE, SETTINGS, CONNECTIONS = "/skills", "/people", "/settings", "/connections"
PLUGINS = "/plugins"
# What the pages save without another look. All of it can be put back.
BY_ITSELF = ("save_skill", "change_loop", "choose_model", "change_limits")
PATHS = (SKILLS, PEOPLE, SETTINGS, CONNECTIONS, PLUGINS)


def add(
    app: FastAPI,
    office: Office,
    personal: Personal,
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
) -> None:
    sent = reader(page, visitor_of, signed_out)
    keys = Keys(office.pool)

    def refused(visitor: Visitor, error: Refused | str, status: int = 400) -> Response:
        return page("note", status, visitor, title="That did not work", text=to_you(str(error)))

    async def change(
        visitor: Visitor, form: Form, path: str, name: str, args: dict[str, Any], then: str
    ) -> Response:
        """Shows the change first, and makes it once the same form comes back with "sure". With
        "auto", the page saves by itself what somebody edits."""
        try:
            if "auto" in form:
                if name not in BY_ITSELF:
                    raise Refused("Look at this change before it is made.")
                await office.save(visitor, name, args, first(form, "seen"))
                return RedirectResponse(then, 303, HEADERS)
            if "sure" in form:
                await office.make(visitor, name, args, first(form, "seen"))
                return RedirectResponse(then, 303, HEADERS)
            review, seen = await office.review(visitor, name, args)
        except Refused as error:
            return refused(visitor, error)
        form["seen"] = [seen]
        return page("review", visitor=visitor, path=path, review=review, form=form)

    # Skills

    @app.get(SKILLS)
    async def skills(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        return page("skills", visitor=visitor, rows=await office.skills(visitor))

    @app.get(f"{SKILLS}/{{name}}")
    async def skill(request: Request, name: str) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        if (row := await office.skill(visitor, name)) is None:
            return refused(visitor, "There is no skill with that name.", 404)
        return page("skill", visitor=visitor, row=row)

    @app.post(SKILLS)
    async def change_skill(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        name = first(form, "name").strip()
        if first(form, "do") == "remove":
            return await change(visitor, form, SKILLS, "remove_skill", {"name": name}, SKILLS)
        args = {"name": name, **{one: first(form, one) for one in ("description", "text")}}
        # The page for a new one must not replace another without a word.
        if first(form, "do") == "add" and await office.skill(visitor, name):
            return refused(visitor, "There is a skill with that name. Choose another one.")
        return await change(visitor, form, SKILLS, "save_skill", args, f"{SKILLS}/{name}")

    @app.post(f"{SKILLS}/files")
    async def upload_skill(request: Request) -> Response:
        """A whole skill, or changes to the files of one. Made at once: a new skill is not in use
        yet, and for the others the page asks first."""
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            # Before all of it is read.
            if not visitor.is_admin:
                raise BadForm("Only an admin can change this.", 403)
            sent = await read_upload(request, visitor)
            name = sent.name
            if sent.do == "files":
                changes = {**sent.files, **dict.fromkeys(sent.remove)}
                await office.change_skill_files(visitor, name, changes, sent.seen)
            else:
                found = package(await _unpacked(sent.files))
                if sent.do == "replace" and found.name != name:
                    raise Refused(f"This one is called {found.name}, not {name}.")
                seen = sent.seen if sent.do == "replace" else "none"
                await office.upload_skill(visitor, found, seen)
                name = found.name
        except BadForm as error:
            return refused(visitor, str(error), error.status)
        except (Refused, BadSkill) as error:
            return refused(visitor, str(error))
        return RedirectResponse(f"{SKILLS}/{name}", 303, HEADERS)

    @app.get(f"{SKILLS}/{{name}}/files/{{path:path}}")
    async def skill_file(request: Request, name: str, path: str) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        if (data := await office.skill_file(name, path)) is None:
            return refused(visitor, "There is no such file.", 404)
        return download(data, path)

    # People

    @app.get(PEOPLE)
    async def people(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        return page("people", visitor=visitor, people=await office.people(visitor), roles=MAY)

    @app.post(PEOPLE)
    async def give_role(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        args = {"person": first(form, "person").strip().lower(), "role": first(form, "role")}
        return await change(visitor, form, PEOPLE, "set_role", args, PEOPLE)

    # What counts for everyone

    async def settings_page(visitor: Visitor, tab: str, new_key: str = "") -> Response:
        return page(
            "settings",
            visitor=visitor,
            house=await office.house(visitor),
            tab=tab,
            # Only their own, for admins too.
            notes=await personal.notes(visitor.person),
            booked=await personal.booked(visitor.person),
            keys=await keys.of(visitor.person),
            new_key=new_key,
        )

    @app.get(SETTINGS)
    async def settings(request: Request, tab: str = "") -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        return await settings_page(visitor, "you" if tab == "you" else "team")

    @app.post(SETTINGS)
    async def change_settings(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        do = first(form, "do")
        try:
            if do == "add_key":
                days = first(form, "days")
                secret = await keys.make(
                    visitor.person,
                    first(form, "name"),
                    int(days) if days.isdecimal() and len(days) < 5 else 0,
                    # Unless they clearly want more.
                    first(form, "may") != "all",
                )
                return await settings_page(visitor, "you", secret)
            if do == "remove_key":
                await keys.remove(visitor.person, UUID(first(form, "id")))
                return RedirectResponse(f"{SETTINGS}?tab=you", 303, HEADERS)
        except ValueError:
            return refused(visitor, "There is no such key.")
        except Refused as error:
            return refused(visitor, error)
        if do == "loop":
            args = {"wishes": first(form, "wishes"), "skills": form.get("skills", [])}
            return await change(visitor, form, SETTINGS, "change_loop", args, SETTINGS)
        if do == "model":
            args = {"agent": ITSELF, "model": first(form, "model") or None}
            return await change(visitor, form, SETTINGS, "choose_model", args, SETTINGS)
        if do not in ("limits", "reset"):
            return refused(visitor, "There is no such change.")
        now = {one.name: one.now for one in (await office.house(visitor)).limits}
        given = {name: first(form, name).strip().lstrip("$") for name in LIMITS}
        args = {name: one for name, one in given.items() if one and f"${one}" != now[name]}
        args = {"reset": True} if do == "reset" else args
        if not args and "auto" in form:
            return RedirectResponse(SETTINGS, 303, HEADERS)
        if not args:
            return refused(visitor, "Nothing is different from what is saved.")
        return await change(visitor, form, SETTINGS, "change_limits", args, SETTINGS)

    # Connections

    @app.get(CONNECTIONS)
    async def connections(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        return page(
            "connections",
            visitor=visitor,
            links=await office.links(),
            # Only their own, for admins too.
            accounts=await personal.accounts(visitor.person),
            code=shown_code(personal.typing.get(visitor.person)),
        )

    @app.get(f"{CONNECTIONS}/{{name}}")
    async def connection(request: Request, name: str) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            link = await office.link(visitor, name)
        except Refused as error:
            return refused(visitor, error, 404)
        mine = [
            one
            for one in await personal.accounts(visitor.person)
            if one.service == link.connection.service
        ]
        return page(
            "connection",
            visitor=visitor,
            link=replace(link, problem=to_you(link.problem)),
            mine=mine[0] if mine else None,
            redirect=office.connections.redirect,
        )

    @app.post(CONNECTIONS)
    async def connect(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        args = {name: first(form, name).strip() for name in ("name", "url", "links_to")}
        args["links_to"] = args["links_to"] or None
        then = f"{CONNECTIONS}/{args['name']}"
        return await change(visitor, form, CONNECTIONS, "add_connection", args, then)

    @app.post(f"{CONNECTIONS}/{{name}}")
    async def change_connection(request: Request, name: str) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        path, do = f"{CONNECTIONS}/{name}", first(form, "do")
        if do == "remove":
            args = {"name": name}
            return await change(visitor, form, path, "remove_connection", args, CONNECTIONS)
        if not visitor.is_admin:
            return refused(visitor, "Only an admin can change connections.", 403)
        try:
            if do == "app":
                await personal.set_app(name, first(form, "id"), first(form, "secret"))
                return RedirectResponse(path, 303, HEADERS)
            if do == "tool":
                tool, mode, seen = (first(form, one) for one in ("tool", "mode", "seen"))
                await office.switch(visitor, name, tool, mode, seen)
                return RedirectResponse(path, 303, HEADERS)
            raise Refused("There is no such change.")
        except Refused as error:
            return refused(visitor, error)

    # Plugins

    @app.get(PLUGINS)
    async def plugins(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        return page("plugins", visitor=visitor, rows=await office.plugins(visitor))

    @app.get(f"{PLUGINS}/{{name}}")
    async def plugin(request: Request, name: str) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        if (row := await office.plugin(visitor, name)) is None:
            return refused(visitor, "There is no such plugin.", 404)
        return page("plugin", visitor=visitor, row=row)

    @app.post(f"{PLUGINS}/files")
    async def upload_plugin(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            # Before all of it is read.
            if not visitor.is_admin:
                raise BadForm("Only an admin can change this.", 403)
            sent = await read_upload(request, visitor)
            files = await _unpacked(sent.files, hidden=True)
            name = await office.upload_plugin(visitor, files)
        except BadForm as error:
            return refused(visitor, str(error), error.status)
        except (Refused, BadSkill) as error:
            return refused(visitor, str(error))
        return RedirectResponse(f"{PLUGINS}/{name}", 303, HEADERS)

    @app.post(f"{PLUGINS}/{{name}}")
    async def change_plugin(request: Request, name: str) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        path, do = f"{PLUGINS}/{name}", first(form, "do")
        if do == "drop":
            try:
                await office.drop_plugin(visitor, name)
            except Refused as error:
                return refused(visitor, error)
            return RedirectResponse(PLUGINS, 303, HEADERS)
        args: dict[str, Any] = {"name": name}
        if do in ("install", "update"):
            answers = {key[7:]: first(form, key) for key in form if key.startswith("answer_")}
            args["answers"] = answers
        elif do == "remove":
            args["keep_agents"] = first(form, "agents") != "remove"
        elif do != "finish":
            return refused(visitor, "There is no such change.")
        then = PLUGINS if do == "remove" else path
        return await change(visitor, form, path, f"{do}_plugin", args, then)


async def _unpacked(files: dict[str, bytes], hidden: bool = False) -> dict[str, bytes]:
    """Those in a zip file, if that is all there is."""
    if len(files) == 1:
        [(path, data)] = files.items()
        if PurePosixPath(path).suffix.lower() in (".zip", ".skill", ".plugin"):
            return await asyncio.to_thread(unzip, data, hidden)
    return files


def download(data: bytes, path: str) -> Response:
    """To save, never to show: it could be a page with a script."""
    name = quote(PurePosixPath(path).name)
    headers = {
        **HEADERS,
        "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(data, media_type="application/octet-stream", headers=headers)


def to_you(text: str) -> str:
    """The rules speak to the agent that passes on what a person wants."""
    for theirs, yours in (
        (
            "They can renew it by sending this message",
            "Renew it under Tools, or tell loop in Slack",
        ),
        (
            "They can do it by sending this message",
            "Do it under Tools, or tell loop in Slack",
        ),
        ("They have not connected", "You have not connected"),
        (", by sending me ", ", under Tools or in Slack with "),
        ("Their ", "Your "),
        ("they were asked", "you looked at it"),
        ("This is their own agent. Change it with save_agent.", "This is your own agent."),
    ):
        text = text.replace(theirs, yours)
    return text
