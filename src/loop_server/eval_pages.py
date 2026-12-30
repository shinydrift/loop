"""The pages of the web application on tests: writing them, running them, and how they went."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlencode
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from loop_server.bad_answers import BadAnswers
from loop_server.cases import Cases, Stored
from loop_server.connect import HEADERS
from loop_server.custom import TOOLS, CustomAgent, Refused
from loop_server.desk import Desk
from loop_server.evals import OUTCOMES, BadCase, kind_of
from loop_server.forms import Form, first, reader
from loop_server.goals import Goals
from loop_server.practice import Cast, Practice, with_change
from loop_server.scores import EvalRun, Last, Scores, folder
from loop_server.traces import ITSELF, Traces
from loop_server.visits import Visitor

PATH = "/evals"
TEST, RUN, RUNS, BAD = f"{PATH}/test", f"{PATH}/run", f"{PATH}/runs", f"{PATH}/bad"


@dataclass(frozen=True)
class Tested:
    """loop itself, or an agent that this visitor may change."""

    agent: CustomAgent | None

    @property
    def name(self) -> str:
        return self.agent.name if self.agent else ITSELF

    @property
    def id(self) -> UUID | None:
        return self.agent.id if self.agent else None

    @property
    def kinds(self) -> list[str]:
        """What its tests can begin with."""
        if self.agent is None:
            return ["message", "conversation", "email", "pull_request", "edit"]
        kind = kind_of(self.agent)
        return (
            ["message", "conversation"]
            if kind == "assistant"
            else ["email" if kind in OUTCOMES else "pull_request"]
        )


@dataclass(frozen=True)
class Summary:
    """How the tests of one agent went the last time."""

    tests: int
    passed: int
    failed: list[str]
    last: Last | None
    is_going: bool


class Tests:
    """What people do with tests, by the rules on who may change an agent."""

    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        self.pool = desk.pool
        self.cases = Cases(desk.pool, folder())
        self.practice = Practice(desk.pool, desk.settings, desk.models)
        self.scores = Scores(desk.pool)
        self.bad = BadAnswers(desk.pool)
        self.goals = Goals(desk.pool)

    async def tested(self, visitor: Visitor) -> list[Tested]:
        """loop's own tests can quote real emails, so only admins see them."""
        found = [Tested(None)] if visitor.is_admin else []
        return found + [Tested(one) for one in await self.desk.changeable(visitor)]

    async def find(self, visitor: Visitor, name: str) -> Tested:
        for one in await self.tested(visitor):
            if one.name == name:
                return one
        raise Refused("There is no such agent whose tests you may see.")

    async def of(self, visitor: Visitor, id: UUID | None) -> Tested:
        for one in await self.tested(visitor):
            if one.id == id:
                return one
        raise Refused("There is no such run, or it is not yours to see.")

    async def run(self, visitor: Visitor, id: str) -> tuple[EvalRun, Tested]:
        run = await self.scores.run(_uuid(id))
        if run is None:
            raise Refused("There is no such run, or it is not yours to see.")
        return run, await self.of(visitor, run.agent_id)

    async def there(self, one: Tested) -> dict[str, Stored]:
        try:
            return await self.cases.all(one.id)
        except BadCase as error:
            raise Refused(f"A file of the server is not a test. {error}") from None

    async def summary(self, one: Tested) -> Summary:
        there, last = await self.there(one), await self.scores.last(one.id)
        ran = {name: last[name] for name in there if name in last}
        return Summary(
            tests=len(there),
            passed=sum(each.passed for each in ran.values()),
            failed=[name for name, each in ran.items() if not each.passed],
            last=max(ran.values(), key=lambda each: each.at, default=None),
            is_going=any(run.is_going for run in await self.scores.runs(one.id)),
        )

    async def make_from(self, visitor: Visitor, id: UUID) -> tuple[Tested, str]:
        """A test from an answer that was bad, and its name."""
        bad = await self.bad.one(id, visitor.person, visitor.is_admin)
        draft = await self.bad.draft(bad)
        one = await self.find(visitor, draft.agent or ITSELF)
        name = await self.cases.save(one.agent, "", json.dumps(draft.case), visitor.person)
        await self.bad.settle(bad.id)
        return one, name

    async def cast(self, visitor: Visitor, one: Tested, usable: list[str]) -> Cast:
        """Who plays what, unless somebody chooses otherwise."""
        settings = self.desk.settings
        model = (await self.desk.tuning.models()).get(one.id, settings.model)
        for run in await self.scores.runs(one.id):
            # What they chose the last time.
            if run.asked_by == visitor.person and run.model == model:
                if {run.judge, run.person} <= set(usable):
                    return Cast(model, run.judge, run.person)
        return Cast(model, self.practice.judge_for(model, usable), model)

    async def start(self, visitor: Visitor, one: Tested, form: Form) -> UUID:
        there = await self.there(one)
        names = form.get("test") or list(there)
        if gone := [name for name in names if name not in there]:
            raise Refused(f"There is no test {gone[0]} any more.")
        usable = await self.practice.choices()
        cast = await self.cast(visitor, one, usable)
        asked = {part: first(form, part) or getattr(cast, part) for part in ("judge", "person")}
        # The model of an agent is for admins to choose, also for a test.
        model = first(form, "model") if visitor.is_admin else ""
        cast = Cast(model or cast.agent, **asked)
        if unknown := {cast.agent, cast.judge, cast.person} - {*usable, cast.agent}:
            raise Refused(f"This server cannot use the model {unknown.pop()}.")
        cases = {name: there[name].case for name in names}
        return await self.practice.start(visitor.person, one.agent, cases, cast)

    async def compare(self, visitor: Visitor, agent: CustomAgent, form: Form) -> UUID:
        """Run all tests of an agent as it is, and as it would be with what is in the form, or as
        it was in the version of that number."""
        one = await self.find(visitor, agent.name)
        # Whatever could not be saved is not worth a run.
        if number := first(form, "number"):
            number = int(number) if number.isdecimal() and len(number) < 9 else 0
            await self.desk.review_restore(visitor, agent, number)
            setup = await self.desk.as_in(visitor, agent, number)
        else:
            await self.desk.review_setup(visitor, agent, form)
            setup = self.desk.filled_in(visitor, agent, form)
        if kind_of(with_change(agent, setup)) != kind_of(agent):
            raise Refused("With this change something else starts it, so its tests do not fit.")
        cases = {name: stored.case for name, stored in (await self.there(one)).items()}
        if not cases:
            raise Refused(
                f"{agent.name} has no tests yet, so there is nothing to compare. Add some under "
                "Evals first."
            )
        cast = await self.cast(visitor, one, await self.practice.choices())
        kept = {
            name: some for name, some in form.items() if name not in ("key", "sure", "do", "try")
        }
        return await self.practice.start(
            visitor.person, agent, cases, cast, {"form": kept, "setup": setup}
        )


def add(
    app: FastAPI,
    tests: Tests,
    traces: Traces,
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
) -> None:
    sent = reader(page, visitor_of, signed_out)

    def refused(visitor: Visitor, error: Refused, status: int = 404) -> Response:
        return page("note", status, visitor, title="That did not work", text=str(error))

    async def overview(visitor: Visitor) -> Response:
        all = await tests.tested(visitor)
        return page(
            "evals",
            visitor=visitor,
            agents=[(one, await tests.summary(one)) for one in all],
            bad=await tests.bad.open(visitor.person, visitor.is_admin),
            left=await tests.practice.left_today(visitor.person),
            is_on=bool(tests.desk.settings.max_eval_usd),
        )

    async def list_page(visitor: Visitor, one: Tested) -> Response:
        usable = await tests.practice.choices()
        return page(
            "agent_evals",
            visitor=visitor,
            one=one,
            cases=await tests.there(one),
            goals=await tests.goals.of(one.id),
            removed=await tests.cases.removed() if one.agent is None else [],
            last=await tests.scores.last(one.id),
            runs=await tests.scores.runs(one.id),
            agreement=await tests.scores.agreement(one.id),
            cast=await tests.cast(visitor, one, usable),
            usable=usable,
            left=await tests.practice.left_today(visitor.person),
            is_on=bool(tests.desk.settings.max_eval_usd),
        )

    async def form_page(
        visitor: Visitor, one: Tested, name: str, body: str, was: str, problem: str = ""
    ) -> Response:
        there = await tests.there(one)
        return page(
            "eval",
            400 if problem else 200,
            visitor,
            one=one,
            name=name,
            was=was,
            body=body,
            goals=await tests.goals.of(one.id),
            stored=there.get(was),
            last=(await tests.scores.last(one.id)).get(was),
            tools=["github", *TOOLS],
            skills=[each.name for each in await tests.desk.skills_to_pick([])]
            if one.agent is None
            else [],
            team=[each.name for each in await tests.desk.agents.all() if not each.reads_strangers]
            if one.agent is None
            else [],
            problem=problem,
        )

    @app.get(PATH)
    async def evals(request: Request, agent: str = "") -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            if not agent:
                return await overview(visitor)
            return await list_page(visitor, await tests.find(visitor, agent))
        except Refused as error:
            return refused(visitor, error)

    @app.get(TEST)
    async def test(request: Request, agent: str = "", name: str = "") -> Response:
        """One test to change, or a new one."""
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            one = await tests.find(visitor, agent)
            if not name:
                return await form_page(visitor, one, "", "", "")
            if name not in (there := await tests.there(one)):
                raise Refused("There is no such test.")
            body = there[name].case.model_dump_json(exclude_defaults=True)
            return await form_page(visitor, one, name, body, name)
        except Refused as error:
            return refused(visitor, error)

    @app.post(TEST)
    async def change(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        do, was = first(form, "do"), first(form, "was")
        name, body = first(form, "name"), first(form, "body")
        try:
            one = await tests.find(visitor, first(form, "agent"))
            if do == "remove":
                await tests.cases.remove(one.agent, was, visitor.person)
            elif do == "restore":
                await tests.cases.restore(one.agent, was)
            elif do != "save":
                raise Refused("There is no such change.")
        except Refused as error:
            return refused(visitor, error, 400)
        if do == "save":
            try:
                saved = await tests.cases.save(one.agent, name, body, visitor.person, was)
            except Refused as error:
                if "auto" in form:
                    return refused(visitor, error, 400)
                return await form_page(visitor, one, name, body, was, str(error))
            if "auto" in form:
                return RedirectResponse(_test(one, saved), 303, HEADERS)
        return RedirectResponse(_list(one), 303, HEADERS)

    @app.post(RUN)
    async def start(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        try:
            one = await tests.find(visitor, first(form, "agent"))
            id = await tests.start(visitor, one, form)
        except Refused as error:
            return refused(visitor, error, 400)
        return RedirectResponse(f"{RUNS}/{id}", 303, HEADERS)

    @app.get(f"{RUNS}/{{id}}")
    async def results(request: Request, id: str) -> Response:
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            run, one = await tests.run(visitor, id)
        except Refused as error:
            return refused(visitor, error)
        there = await tests.there(one)
        # One that was changed since does not say what was asked then.
        same = {
            name: kept.case
            for name, kept in there.items()
            if kept.changed_at is None or kept.changed_at < (run.started_at or run.asked_at)
        }
        return page(
            "eval_run",
            visitor=visitor,
            one=one,
            run=run,
            results=await tests.scores.results(run.id),
            before=await tests.scores.last(one.id, run.seq),
            ratings=await tests.scores.ratings(run.id, visitor.person),
            agreement=(await tests.scores.agreement(one.id)).get(run.judge),
            there=set(there),
            cases=same | await tests.scores.cases(run.id),
        )

    @app.post(f"{RUNS}/{{id}}")
    async def answer(request: Request, id: str) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        do = first(form, "do")
        try:
            run, _ = await tests.run(visitor, id)
            if do == "stop":
                await tests.practice.stop(run.id)
            elif do in ("agree", "disagree"):
                place, goal = (first(form, part) for part in ("place", "goal"))
                if not (_is_number(place) and _is_number(goal)) or not await tests.scores.rate(
                    run.id, int(place), int(goal), visitor.person, do == "agree"
                ):
                    raise Refused("There is no such verdict.")
            else:
                raise Refused("There is no such change.")
        except Refused as error:
            return refused(visitor, error, 400)
        return RedirectResponse(f"{RUNS}/{run.id}", 303, HEADERS)

    @app.post(BAD)
    async def mark(request: Request) -> Response:
        if isinstance(got := await sent(request), Response):
            return got
        visitor, form = got
        try:
            if first(form, "do") == "settle":
                bad = await tests.bad.one(
                    _uuid(first(form, "id")), visitor.person, visitor.is_admin
                )
                await tests.bad.settle(bad.id)
                return RedirectResponse(PATH, 303, HEADERS)
            if first(form, "id"):
                one, name = await tests.make_from(visitor, _uuid(first(form, "id")))
                return RedirectResponse(_test(one, name), 303, HEADERS)
            thread, run = _uuid(first(form, "thread")), _uuid(first(form, "run"))
            # The same check as for reading the conversation.
            trace = await traces.read(visitor, thread, run)
            if trace is None or trace.chosen.id != run:
                raise Refused("There is no such conversation, or it is not yours to see.")
            id = await tests.bad.mark(run, visitor.person, first(form, "note"))
            if first(form, "do") == "test":
                one, name = await tests.make_from(visitor, id)
                return RedirectResponse(_test(one, name), 303, HEADERS)
        except Refused as error:
            return refused(visitor, error, 400)
        return RedirectResponse(f"/conversations/{thread}?run={run}", 303, HEADERS)


def _list(one: Tested) -> str:
    return f"{PATH}?{urlencode({'agent': one.name})}"


def _test(one: Tested, name: str) -> str:
    return f"{TEST}?{urlencode({'agent': one.name, 'name': name})}"


def _is_number(text: str) -> bool:
    return text.isdecimal() and len(text) < 9


def _uuid(text: str) -> UUID:
    try:
        return UUID(text)
    except ValueError:
        raise Refused("There is no such thing here.") from None
