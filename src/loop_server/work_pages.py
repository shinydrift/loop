"""The pages of the web application on work items: what is open and what is closed, and one item."""

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from loop_server.connect import HEADERS
from loop_server.custom import Refused
from loop_server.forms import first, reader
from loop_server.visits import Visitor
from loop_server.work import Work

PATH = "/work"


def add(
    app: FastAPI,
    work: Work,
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
) -> None:
    @app.get(PATH)
    async def work_page(request: Request, show: str = "open") -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        closed = show == "closed"
        items = await work.seen(visitor.person, visitor.is_admin, closed)
        return page("work", visitor=visitor, items=items, closed=closed)

    @app.get(f"{PATH}/{{number}}")
    async def item_page(request: Request, number: str) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        found = await work.read(visitor.person, visitor.is_admin, _number(number))
        if found is None:
            # The same for both, so that it does not tell which ones exist.
            text = "There is no such work item, or it is not yours to see."
            return page("note", 404, visitor, title="Not found", text=text)
        return page("work_item", visitor=visitor, item=found[0], history=found[1])

    sent = reader(page, visitor_of, signed_out)

    @app.post(f"{PATH}/{{number}}")
    async def decide(request: Request, number: str) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        try:
            do = first(form, "do")
            text = first(form, "text")
            if do == "tell":
                # Only for the owner, as an agent takes it for their word.
                await work.notify(text, visitor.person, number=_number(number), by_person=True)
                return RedirectResponse(f"{PATH}/{_number(number)}", 303, HEADERS)
            if do not in ("done", "dropped", "reopen"):
                raise Refused("There is no such change.")
            await work.decide(visitor.person, visitor.is_admin, _number(number), do, text)
        except Refused as error:
            return page("note", 400, visitor, title="That did not work", text=str(error))
        return RedirectResponse(f"{PATH}/{_number(number)}", 303, HEADERS)


def _number(text: str) -> int:
    return int(text) if text.isascii() and text.isdecimal() and len(text) < 19 else 0
