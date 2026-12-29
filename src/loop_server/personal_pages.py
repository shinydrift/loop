"""The pages of the web application with what is one person's own. See personal.py."""

from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from loop_server.connect import HEADERS
from loop_server.custom import Refused
from loop_server.forms import first, reader
from loop_server.office import Office
from loop_server.office_pages import CONNECTIONS, SETTINGS
from loop_server.personal import Personal
from loop_server.visits import Visitor

WAITING = "/waiting"
PATHS = (WAITING,)
# Where forms go. What they change is shown among the connections and the settings.
ACCOUNTS, NOTES = "/accounts", "/notes"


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

    @app.post(ACCOUNTS)
    async def change_account(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        person, do, service = visitor.person, first(form, "do"), first(form, "service")
        try:
            if do == "connect":
                if link := await personal.connect(person, service):
                    return page("leave", visitor=visitor, link=link)
            elif do == "key":
                await personal.save_key(person, service, first(form, "secret"))
            elif do == "disconnect":
                await personal.disconnect(person, service)
            else:
                raise Refused("There is no such change.")
        except Refused as error:
            return refused(visitor, error)
        return RedirectResponse(CONNECTIONS, 303, HEADERS)

    @app.post(NOTES)
    async def change_notes(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        person, do = visitor.person, first(form, "do")
        try:
            if do == "note":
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
        return RedirectResponse(f"{SETTINGS}?tab=you", 303, HEADERS)
