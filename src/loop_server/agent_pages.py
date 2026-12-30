"""The pages of the web application on which people see and change agents."""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from loop_server.connect import HEADERS
from loop_server.custom import CustomAgent, Refused
from loop_server.desk import DAYS, Desk
from loop_server.eval_pages import RUNS, Tested, Tests
from loop_server.forms import Form, first, reader
from loop_server.visits import Visitor

PATH = "/agents"
TABS = ("setup", "goals", "versions", "knows")


def add(
    app: FastAPI,
    desk: Desk,
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
    tests: Tests,
) -> None:
    def refused(visitor: Visitor, error: Refused, status: int = 404) -> Response:
        return page("note", status, visitor, title="That did not work", text=str(error))

    async def list_page(visitor: Visitor, status: int = 200, **filled_in: str) -> Response:
        return page(
            "agents",
            status,
            visitor,
            agents=await desk.rows(visitor),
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
        one = await desk.page(visitor, agent, form)
        # What only those who may change it get to see.
        goals, standings, summary = [], [], None
        if one.row.can_change:
            goals = await tests.goals.seen(visitor.person)
            standings = await tests.goals.look(visitor.person)
            summary = await tests.summary(Tested(agent))
        return page(
            "agent",
            400 if problem else 200,
            visitor,
            one=one,
            goals=goals,
            standings=[each for each in standings if each.agent_id == agent.id],
            tests=summary,
            can_test=bool(desk.settings.max_eval_usd),
            reads_answers=bool(desk.settings.max_goal_usd),
            tab=tab,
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

    sent = reader(page, visitor_of, signed_out)

    @app.post(PATH)
    async def add_agent(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        name, instructions = first(form, "name").strip(), first(form, "instructions")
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
        is only shown at first, and made once the same form comes back with "sure". With "auto", the
        page saves by itself what somebody edits, and shows on its own what is wrong with it."""
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        try:
            found = await desk.find(visitor, name)
        except Refused as error:
            return refused(visitor, error)
        if "try" in form:
            try:
                run = await tests.compare(visitor, found, form)
            except Refused as error:
                if "number" in form:
                    return await agent_page(visitor, found, "versions", str(error))
                return await agent_page(visitor, found, "setup", str(error), form)
            return RedirectResponse(f"{RUNS}/{run}", 303, HEADERS)
        change = CHANGES.get(first(form, "do"))
        if change is None or ("auto" in form and first(form, "do") not in BY_ITSELF):
            return refused(visitor, Refused("There is no such change."), 400)
        tab, make = change
        try:
            review = await make(tests if tab == "goals" else desk, visitor, found, form)
        except Refused as error:
            if "auto" in form:
                return refused(visitor, error, 400)
            kept, text = form if tab == "setup" and "instructions" in form else None, ""
            if tab in ("knows", "goals"):
                text = first(form, "text")
            return await agent_page(visitor, found, tab, str(error), kept, text)
        if review is None:
            if first(form, "back") == "list" or first(form, "do") == "remove":
                return RedirectResponse(PATH, 303, HEADERS)
            query = "" if tab == "setup" else f"?tab={tab}"
            renamed = first(form, "to") if first(form, "do") == "rename" else ""
            return RedirectResponse(f"{PATH}/{renamed or found.name}{query}", 303, HEADERS)
        return page("review", 200, visitor, path=f"{PATH}/{found.name}", review=review, form=form)


async def _setup(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    if "sure" not in form and "auto" not in form:
        return await desk.review_setup(visitor, agent, form)
    await desk.save_setup(visitor, agent, form)


async def _model(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    model = first(form, "model")
    if "sure" not in form and "auto" not in form:
        review, seen = await desk.review_model(visitor, agent, model)
        form["seen"] = [seen]
        return review
    await desk.set_model(visitor, agent, model, first(form, "seen"))


async def _restore(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    number = first(form, "number")
    number = int(number) if number.isdecimal() and len(number) < 9 else 0
    if "sure" not in form:
        return await desk.review_restore(visitor, agent, number)
    await desk.restore(visitor, agent, number, first(form, "version"))


async def _remove(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    if "sure" not in form:
        return await desk.review_remove(visitor, agent)
    await desk.remove(visitor, agent)


async def _pause(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    # Pressed twice, it is still what they wanted.
    if agent.paused != (pause := first(form, "do") == "pause"):
        await desk.pause(visitor, agent, pause)


async def _teach(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    await desk.teach(visitor, agent, first(form, "text"))


async def _unteach(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    await desk.unteach(visitor, agent, first(form, "text"))


async def _goals(tests: Tests, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    on, shown = _ids(form.get("goals", [])), _ids(first(form, "shown").split())
    await tests.goals.choose_for(visitor.person, agent.id, on, shown)


async def _goal(tests: Tests, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    await tests.goals.add(visitor.person, first(form, "text"), [agent.name])


def _ids(texts: list[str]) -> list[UUID]:
    try:
        return [UUID(one) for one in texts]
    except ValueError:
        raise Refused("There is no such goal.") from None


async def _rename(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    form["to"] = [await desk.rename(visitor, agent, first(form, "name"))]


async def _look(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> None:
    await desk.set_look(visitor, agent, first(form, "icon"), first(form, "color"))


async def _owner(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    owner = first(form, "owner")
    if "sure" not in form:
        return await desk.review_owner(visitor, agent, owner)
    await desk.set_owner(visitor, agent, owner, first(form, "version"))


async def _agree(desk: Desk, visitor: Visitor, agent: CustomAgent, form: Form) -> Any:
    agree = first(form, "do") == "agree"
    if "sure" not in form:
        return await desk.review_agree(visitor, agent, agree)
    await desk.agree(visitor, agent, agree, first(form, "version"))


# What the page saves without another look. All of it can be put back.
BY_ITSELF = ("setup", "model", "rename", "look", "goals")

# By what the form says, the part of the page that it is on, and what makes it. That returns what
# to look at first, or nothing once it is done.
CHANGES = {
    "rename": ("setup", _rename),
    "look": ("setup", _look),
    "owner": ("setup", _owner),
    "agree": ("setup", _agree),
    "disagree": ("setup", _agree),
    "setup": ("setup", _setup),
    "model": ("setup", _model),
    "remove": ("setup", _remove),
    "pause": ("setup", _pause),
    "resume": ("setup", _pause),
    "restore": ("versions", _restore),
    "goals": ("goals", _goals),
    "goal": ("goals", _goal),
    "teach": ("knows", _teach),
    "unteach": ("knows", _unteach),
}
