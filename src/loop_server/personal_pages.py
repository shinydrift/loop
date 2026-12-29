"""The pages of the web application with what is one person's own. See personal.py."""

from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from loop_server.connect import HEADERS
from loop_server.custom import Refused
from loop_server.forms import first, reader
from loop_server.office import Office
from loop_server.personal import Personal, shown_code
from loop_server.visits import Visitor

WAITING, YOU = "/waiting", "/you"
PATHS = (WAITING, YOU)


def add(
    app: FastAPI,
    office: Office,
    personal: Personal,
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
) -> None:
    sent = reader(page, visitor_of, signed_out)

    def refused(visitor: Visitor, error: Refused | str) -> Response:
        return page("note", 400, visitor, title="That did not work", text=str(error))

    @app.get(WAITING)
    async def waiting(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            offer = await office.review(visitor, "answer_email_offer", {"agree": True})
        except Refused:
            offer = None  # Nothing was suggested.
        return page(
            "waiting",
            visitor=visitor,
            asked=await personal.asked(visitor.person),
            wants=await personal.wants_to_run(visitor.person),
            offer=offer,
        )

    @app.post(WAITING)
    async def answer(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        yes = first(form, "answer") == "approve"
        if first(form, "answer") not in ("approve", "decline"):
            return refused(visitor, "Say yes or no to it.")
        try:
            if first(form, "do") == "offer":
                args = {"agree": yes}
                seen = first(form, "seen")
                if not yes:
                    # A no is a no to whatever it is by now.
                    _, seen = await office.review(visitor, "answer_email_offer", args)
                await office.make(visitor, "answer_email_offer", args, seen)
            else:
                run_id, id = UUID(first(form, "run")), UUID(first(form, "id"))
                await personal.answer(visitor.person, run_id, id, yes)
        except ValueError:
            return refused(visitor, "There is no such question.")
        except Refused as error:
            return refused(visitor, error)
        return RedirectResponse(WAITING, 303, HEADERS)

    @app.get(YOU)
    async def you(request: Request) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        person = visitor.person
        return page(
            "you",
            visitor=visitor,
            accounts=await personal.accounts(person),
            code=shown_code(personal.typing.get(person)),
            notes=await personal.notes(person),
            booked=await personal.booked(person),
        )

    @app.post(YOU)
    async def change(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        person, do = visitor.person, first(form, "do")
        service = first(form, "service")
        try:
            if do == "connect":
                if link := await personal.connect(person, service):
                    return page("leave", visitor=visitor, link=link)
            elif do == "key":
                await personal.save_key(person, service, first(form, "secret"))
            elif do == "disconnect":
                await personal.disconnect(person, service)
            elif do == "note":
                await personal.add_note(person, first(form, "text"))
            elif do == "forget":
                await personal.remove_note(person, first(form, "id"))
            elif do == "cancel":
                await personal.cancel(person, UUID(first(form, "id")))
            else:
                raise Refused("There is no such change.")
        except ValueError:
            return refused(visitor, "There is no such booked work.")
        except Refused as error:
            return refused(visitor, error)
        return RedirectResponse(YOU, 303, HEADERS)
