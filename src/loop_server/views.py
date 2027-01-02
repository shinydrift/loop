"""What each page of the web application gets to show, as plain data.

The pages themselves are in web/, made with React and the components of shadcn/ui. A browser gets
nothing but what is named here. So a page can only show, and somebody can only find in it, what
these functions give away. Times, durations and amounts come as words, in the person's timezone.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from loop_server.bad_answers import BadAnswer
from loop_server.cases import Stored
from loop_server.connection_admin import WARNINGS
from loop_server.connections import MODES
from loop_server.custom import CustomAgent
from loop_server.desk import AS_IT_IS, Change, Choice, Page, Review, Row, schedule
from loop_server.eval_pages import Summary, Tested
from loop_server.evals import NOW, Case, turns_from
from loop_server.formats import from_slack
from loop_server.goals import Goal
from loop_server.goals import Shown as ShownGoal
from loop_server.health import Health
from loop_server.health_limits import MEASURES
from loop_server.keys import DAYS, Key
from loop_server.memory import Note
from loop_server.office import OFF, Colleague, House, PluginRow, SkillRow
from loop_server.office import Link as Connected
from loop_server.office_pages import to_you
from loop_server.personal import Account
from loop_server.practice import Cast
from loop_server.questions import Asked as Question
from loop_server.schedules import Schedule
from loop_server.scores import EvalResult, EvalRun, Last
from loop_server.standing import MET, MISSED, NO_DATA, Standing, Subject
from loop_server.suggestions import SUGGESTED, Finding, Made
from loop_server.traces import ITSELF, Trace, Turn
from loop_server.visits import Visitor
from loop_server.wording import show_hidden
from loop_server.work import Event as WorkEvent
from loop_server.work import Item as WorkItem

type Data = dict[str, Any]


def when(at: datetime, visitor: Visitor) -> str:
    """On the clocks of whoever looks."""
    there = at.astimezone(visitor.timezone)
    today = datetime.now(visitor.timezone).date()
    if there.date() == today:
        return f"Today {there:%H:%M}"
    return f"{there:%a %d %b %H:%M}" if there.year == today.year else f"{there:%d %b %Y}"


def took(seconds: float | None) -> str:
    if seconds is None:
        return ""
    if seconds < 60:
        return f"{seconds:.1f} s"
    if seconds < 3600:
        return f"{seconds // 60:.0f} min {seconds % 60:.0f} s"
    if seconds < 86_400:
        return f"{seconds // 3600:.0f} h {seconds % 3600 // 60:.0f} min"
    return f"{seconds // 86_400:.0f} d {seconds % 86_400 // 3600:.0f} h"


def dollars(amount: float) -> str:
    return f"${amount:.3f}" if 0 < amount < 0.1 else f"${amount:,.2f}"


def _model(name: str) -> str:
    return name.partition(":")[2] or name


def _health(
    visitor: Visitor,
    health: Health,
    ranges: Mapping[int, str],
    days: int,
    agents: list[str],
    agent: str,
    subjects: Sequence[Subject],
) -> Data:
    return {
        "days": days,
        "ranges": [{"value": str(one), "label": text} for one, text in ranges.items()],
        "agents": agents,
        "agent": agent,
        "alerts": [
            {
                "kind": one.kind,
                "title": one.title,
                "agent": one.agent,
                "text": one.text,
                "link": one.link,
                "leads_to": one.leads_to,
            }
            for one in health.alerts
        ],
        "limits": [_standing(visitor, one) for one in health.limits],
        # Whom this visitor may set limits for.
        "limited": [one.name for one in subjects],
        "measures": [{"value": name, "label": label} for name, (label, _) in MEASURES.items()],
        "runs": health.runs,
        "failed": health.failed,
        "cost": dollars(health.cost),
        "cost_today": dollars(health.days[-1].cost),
        "day_limit": dollars(health.day_limit) if health.day_limit else None,
        "waiting": health.waiting,
        "longest_wait": took(health.longest_wait),
        "chart": [
            {
                "day": f"{day.date:%a %d %b}",
                "short": f"{day.date:%a %d}" if days <= 7 else f"{day.date:%d %b}",
                "done": day.done,
                "failed": day.failed,
                "other": day.other,
                "cost": round(day.cost, 4),
                "spent": dollars(day.cost),
            }
            for day in health.days
        ],
        "limit_line": health.day_limit if health.draws_limit else None,
        "by_agent": [
            {
                "name": row.name,
                "runs": row.runs,
                "failed": row.failed,
                "typical": took(row.typical),
                "slow": took(row.slow),
                "cost": dollars(row.cost),
            }
            for row in health.agents
        ],
        "tools": [
            {
                "name": row.name,
                "agent": row.agent,
                "runs": row.runs,
                "failed": row.failed,
                "typical": took(row.typical),
                "problem": row.problem if row.at else "",
                "at": when(row.at, visitor) if row.at else "",
            }
            for row in health.tools
        ],
    }


def _turn(visitor: Visitor, turn: Turn) -> Data:
    """Without what was said, which only the page of the conversation has."""
    return {
        "id": str(turn.id),
        "thread": str(turn.thread_id),
        "title": turn.title,
        "agent": turn.agent,
        "person": turn.person,
        "began": turn.began,
        "outcome": turn.outcome,
        "time": took(turn.seconds) if turn.seconds else "",
        "cost": dollars(turn.cost),
        "at": when(turn.at, visitor),
    }


def _conversations(
    visitor: Visitor,
    turns: Sequence[Turn],
    agents: list[str],
    agent: str,
    show: str,
    shows: Sequence[tuple[str, str]],
    more: str | None,
    newest: str | None,
    keep_days: int,
) -> Data:
    return {
        "turns": [_turn(visitor, turn) for turn in turns],
        "agents": agents,
        "agent": agent,
        "show": show,
        "shows": [{"value": value, "label": label} for value, label in shows],
        "more": more,
        "newest": newest,
        "keep_days": keep_days,
    }


RUNNING = ("In progress", "Waiting for a yes")


def _conversation(
    visitor: Visitor,
    trace: Trace,
    marked: Mapping[UUID, str],
    testable: list[str],
) -> Data:
    return {
        "turn": _turn(visitor, trace.chosen),
        "turns": [
            {
                **_turn(visitor, one),
                "asked": from_slack(one.asked) if one.asked_in == "slack" else one.asked,
                "answer": one.answer,
                "answered_at": when(one.finished_at, visitor) if one.finished_at else "",
                "asked_is_text": one.asked_in == "text",
                "answer_is_text": one.answer_in == "text",
                "has_links": one.has_links,
                "files": [
                    {"id": str(file.id), "name": file.short, "size": _size(file.size)}
                    for file in one.files
                ],
                "bad": marked.get(one.id, ""),
                "can_test": one.agent in testable,
            }
            for one in trace.turns
        ],
        "has_more": trace.has_more,
        "waited": took(trace.waited) if trace.waited else "",
        "is_running": any(one.outcome in RUNNING for one in trace.turns),
        "steps": [_step(step.plain()) for step in trace.steps],
    }


def _step(kept: Mapping[str, Any]) -> Data:
    return {
        **{key: one for key, one in kept.items() if key != "seconds"},
        "time": took(kept["seconds"]),
    }


def _row(row: Row) -> Data:
    return {
        "name": row.name,
        "does": row.does,
        "owner": row.owner,
        "starts": row.starts,
        "model": _model(row.model),
        "runs": row.runs,
        "failed": row.failed,
        "trouble": row.trouble,
        "can_change": row.can_change,
        # loop itself has no page, and cannot be paused.
        "is_itself": row.agent is None,
        "paused": bool(row.agent and row.agent.paused),
        "version": str(row.agent.version) if row.agent else "",
    }


def _agents(
    visitor: Visitor,
    agents: Sequence[Row],
    can_add: bool,
    name: str,
    instructions: str,
    problem: str,
) -> Data:
    return {
        "agents": [_row(row) for row in agents],
        "can_add": can_add,
        "name": name,
        "instructions": instructions,
        "problem": problem,
    }


def _changes(changes: Sequence[Change]) -> list[Data]:
    return [
        {"what": one.what, "now": one.now, "then": one.then, "lines": one.lines} for one in changes
    ]


def _choices(choices: Sequence[Choice], can_change: bool) -> list[Data]:
    return [
        {
            "name": one.name,
            "title": one.title,
            "about": one.about,
            "rule": one.rule,
            "is_on": one.is_on,
            "group": one.group,
        }
        for one in choices
        if can_change or one.is_on
    ]


def _agent(
    visitor: Visitor,
    one: Page,
    goals: Sequence[ShownGoal],
    standings: Sequence[Standing],
    tests: Summary | None,
    can_test: bool,
    reads_answers: bool,
    tab: str,
    all_days: Mapping[str, str],
    problem: str,
    text: str,
) -> Data:
    agent, may = one.agent, one.row.can_change
    days = [{"value": value, "label": label} for value, label in all_days.items()]
    if one.days == AS_IT_IS:
        days.insert(0, {"value": AS_IT_IS, "label": f"As it is: {agent.cron}"})
    return {
        **_row(one.row),
        "tab": tab,
        "problem": problem,
        "text": text,
        "triggers": one.triggers,
        "is_yours": agent.owner == visitor.person,
        "watches_inbox": agent.watches_inbox,
        "reads_strangers": agent.reads_strangers,
        "runs_as": agent.runner if agent.cron or agent.watches else "",
        "instructions": one.args["instructions"],
        "goals": _goal_choices(goals, agent.id, standings, reads_answers),
        "tests": tests and _summary(visitor, tests),
        "can_test": can_test,
        "reads_answers": reads_answers,
        "tools": _choices(one.tools, may),
        "skills": _choices(one.skills, may),
        "repositories": one.repositories,
        "saved_runs_as": one.runs_as,
        "notes": "no" if one.args.get("without_notes") else "yes",
        "channel": one.channel,
        "places": [{"value": place.channel, "label": place.label} for place in one.places]
        if may
        else [],
        # Whether whoever looks is the one whom it runs as, by the wish of somebody else.
        "is_for_you": agent.runs_as == visitor.person,
        "waits_for_you": agent.waits_for == visitor.person,
        "days": one.days,
        "all_days": days,
        "time": one.time,
        "timezone": one.timezone,
        "full_model": one.row.model,
        "models": one.models,
        "default_model": one.default_model,
        "own_model": one.own_model,
        "about_models": one.about_models,
        "warning": one.warning,
        "versions": [
            {
                "number": version.number,
                "what": version.what,
                "saved_by": version.saved_by,
                "at": when(version.at, visitor),
                "changes": _changes(version.changes),
            }
            for version in one.versions
        ],
        "keeps_knowledge": one.keeps_knowledge,
        "uses_knowledge": "knowledge" in agent.tools,
        "knows": None
        if one.knows is None
        else [
            {
                "text": entry.text,
                "added_by": entry.added_by,
                "added_at": when(entry.added_at, visitor),
            }
            for entry in one.knows
        ],
    }


# What to say once each change is made, by what the form asked for.
_DONE = {
    "setup": "Changes saved",
    "model": "Model changed",
    "restore": "Earlier version restored",
    "remove": "Removed",
    "owner": "Handed over",
    "agree": "It runs as you now",
    "disagree": "It no longer runs as you",
}


def _review(visitor: Visitor, path: str, review: Review, form: Mapping[str, Sequence[str]]) -> Data:
    do = form["do"][0] if form.get("do") else ""
    return {
        "path": path,
        "done": _DONE.get(do, "Saved"),
        "is_removal": do == "remove",
        # The tests of an agent can say what a change to it does.
        "can_try": do == "setup",
        "goes_on": do in ("setup", "loop", "add", "save"),
        "title": review.title,
        "button": review.button,
        "text": review.text,
        "changes": _changes(review.changes),
        # What was sent, to send once more with a yes.
        "form": [
            [key, one] for key, some in form.items() if key not in ("key", "sure") for one in some
        ],
    }


def _standing(visitor: Visitor, one: Standing) -> Data:
    return {
        "id": str(one.id),
        "agent": one.agent,
        "title": one.title,
        "target": one.target,
        "now": one.now,
        "state": one.state,
        "note": one.note,
        "read_at": when(one.read_at, visitor) if one.read_at else "",
        "misses": [
            {"reason": miss.reason, "link": f"/conversations/{miss.thread_id}?run={miss.turn}"}
            for miss in one.misses
        ],
    }


def _goal_choices(
    goals: Sequence[ShownGoal],
    agent: UUID,
    standings: Sequence[Standing],
    reads_answers: bool,
) -> list[Data]:
    """What one agent can have, with those that it has first. As _choices."""
    by_goal = {one.id: one for one in standings}
    found = []
    for one in goals:
        now = by_goal.get(one.goal.id)
        about = f"In real use: {now.note.lower()}" if now and now.now else ""
        found.append(
            {
                "name": str(one.goal.id),
                "title": one.goal.text,
                "about": about,
                "rule": now.state if now and now.now else "",
                "is_on": any(subject.id == agent for subject in one.agents),
                "group": "",
            }
        )
    return sorted(found, key=lambda one: not one["is_on"])


def _shown_goal(visitor: Visitor, one: ShownGoal, standings: Sequence[Standing]) -> Data:
    mine = [_standing(visitor, each) for each in standings if each.id == one.goal.id]
    states = {each["state"] for each in mine}
    return {
        "id": str(one.goal.id),
        "text": one.goal.text,
        "made_by": one.goal.made_by,
        "may_change": one.may_change,
        "others": one.others,
        "standings": mine,
        "state": next((state for state in (MISSED, MET, NO_DATA) if state in states), ""),
    }


def _goals(
    visitor: Visitor,
    shown: Sequence[ShownGoal],
    standings: Sequence[Standing],
    subjects: Sequence[Subject],
    most_usd: Decimal,
    enough: int,
) -> Data:
    return {
        "goals": [_shown_goal(visitor, one, standings) for one in shown],
        "agents": [one.name for one in subjects],
        "most_usd": dollars(float(most_usd)) if most_usd else None,
        "enough": enough,
    }


def _goal(
    visitor: Visitor,
    one: ShownGoal,
    standings: Sequence[Standing],
    subjects: Sequence[Subject],
    most_usd: Decimal,
    enough: int,
) -> Data:
    return {
        **_shown_goal(visitor, one, standings),
        "agents": [one.name for one in subjects],
        "most_usd": dollars(float(most_usd)) if most_usd else None,
        "enough": enough,
    }


def _summary(visitor: Visitor, one: Summary) -> Data:
    return {
        "tests": one.tests,
        "passed": one.passed,
        "failed": one.failed,
        "ran_at": when(one.last.at, visitor) if one.last else "",
        "run": str(one.last.run) if one.last else "",
        "is_going": one.is_going,
    }


def _run(visitor: Visitor, run: EvalRun) -> Data:
    return {
        "id": str(run.id),
        "at": when(run.started_at or run.asked_at, visitor),
        "status": run.status,
        "is_going": run.is_going,
        "stopping": run.is_going and run.stop_asked,
        "model": _model(run.model),
        "judge": _model(run.judge),
        "person": _model(run.person) if run.person else "",
        # A model that checks its own answers is too kind to them.
        "judges_itself": run.judge == run.model,
        "asked_by": run.asked_by or "",
        "compares": run.candidate is not None,
        "passed": run.passed,
        "cases": run.cases,
        "changed_passed": run.changed_passed,
        "changed_cases": run.changed_cases,
        "void": run.void,
        "results": run.results,
        "planned": run.planned,
        "problem": run.problem or "",
        "cost": dollars(run.cost_usd),
    }


# What a test of one shot can begin with.
INPUTS = {
    "message": "Message",
    "email": "Email",
    "pull_request": "Pull request",
    "edit": "Changed draft",
}


def _evals(
    visitor: Visitor,
    agents: Sequence[tuple[Tested, Summary]],
    bad: Sequence[BadAnswer],
    left: Decimal,
    is_on: bool,
) -> Data:
    names = [one.name for one, _ in agents]
    return {
        "agents": [{"name": one.name, **_summary(visitor, each)} for one, each in agents],
        "bad": [
            {
                "id": str(each.id),
                "note": each.note,
                "by": each.marked_by,
                "at": when(each.marked_at, visitor),
                "agent": each.agent or ITSELF,
                "link": f"/conversations/{each.thread_id}?run={each.run_id}",
                "can_test": (each.agent or ITSELF) in names,
            }
            for each in bad
        ],
        "left": dollars(float(left)),
        "is_on": is_on,
    }


def _agent_evals(
    visitor: Visitor,
    one: Tested,
    cases: Mapping[str, Stored],
    goals: Sequence[Goal],
    removed: list[str],
    last: Mapping[str, Last],
    runs: Sequence[EvalRun],
    agreement: Mapping[str, tuple[int, int]],
    cast: Cast,
    usable: list[str],
    left: Decimal,
    is_on: bool,
) -> Data:
    return {
        "agent": one.name,
        "is_itself": one.agent is None,
        "goals": len(goals),
        "tests": [
            {
                "name": name,
                "about": _about(stored.case),
                "is_conversation": stored.case.conversation is not None,
                "changed_by": stored.changed_by or "",
                "passed": last[name].passed if name in last else None,
                "at": when(last[name].at, visitor) if name in last else "",
            }
            for name, stored in cases.items()
        ],
        "removed": removed,
        "runs": [_run(visitor, run) for run in runs],
        "agreement": [
            {"judge": _model(judge), "agreed": agreed, "rated": rated}
            for judge, (agreed, rated) in agreement.items()
        ],
        "cast": {"model": cast.agent, "judge": cast.judge, "person": cast.person},
        "models": usable,
        "left": dollars(float(left)),
        "is_on": is_on,
    }


def _about(case: Case) -> str:
    """What a test is about, for a list."""
    if case.why:
        return case.why
    if case.conversation:
        return case.conversation.wants
    if case.email:
        return case.email.subject
    if case.pull_request:
        return case.pull_request.title
    return case.edit.sent if case.edit else case.message or ""


def _eval(
    visitor: Visitor,
    one: Tested,
    name: str,
    was: str,
    body: str,
    goals: Sequence[Goal],
    stored: Stored | None,
    last: Last | None,
    tools: list[str],
    skills: list[str],
    team: list[str],
    problem: str,
) -> Data:
    return {
        "agent": one.name,
        "name": name,
        "was": was,
        # As they filled it in, also if it is not complete.
        "body": body,
        "goals": [{"value": str(goal.id), "label": goal.text} for goal in goals],
        "inputs": [{"value": kind, "label": INPUTS[kind]} for kind in one.kinds if kind in INPUTS],
        "can_talk": "conversation" in one.kinds,
        "is_itself": one.agent is None,
        "is_shipped": bool(stored and stored.is_shipped),
        "changed_by": (stored and stored.changed_by) or "",
        "changed_at": when(stored.changed_at, visitor) if stored and stored.changed_at else "",
        "last_run": str(last.run) if last else "",
        "last_passed": last.passed if last else None,
        "tools": tools,
        "skills": skills,
        "team": team,
        "problem": problem,
    }


def _eval_run(
    visitor: Visitor,
    one: Tested,
    run: EvalRun,
    results: Sequence[EvalResult],
    before: Mapping[str, Last],
    ratings: Mapping[tuple[int, int], bool],
    agreement: tuple[int, int] | None,
    there: set[str],
    cases: Mapping[str, Case],
) -> Data:
    of_agent = {goal["text"] for goal in run.goals}

    def older(result: EvalResult, cases: Mapping[str, Case]) -> list[Data]:
        """From before what was said was kept."""
        return [asdict(turn) for turn in turns_from(result.answer, cases.get(result.name))]

    def shown(result: EvalResult) -> Data:
        old = before.get(result.name)
        return {
            "place": result.place,
            "outcome": result.outcome,
            "problems": result.problems,
            "met": result.met,
            "verdicts": [
                {
                    "goal": goal,
                    "met": met,
                    "reason": reason,
                    "is_own": bool(of_agent) and goal not in of_agent,
                    "agrees": ratings.get((result.place, number)),
                }
                for number, (goal, met, reason) in enumerate(result.verdicts)
            ],
            "turns": [
                {
                    "said": turn["said"],
                    "is_text": turn["is_text"],
                    "answer": turn["answer"],
                    "steps": [_step(step) for step in turn.get("steps", ())],
                }
                for turn in result.turns or older(result, cases)
            ],
            "side": result.side,
            "was": old.passed if old and result.side == NOW else None,
        }

    by_name: dict[str, list[Data]] = {}
    for result in results:
        by_name.setdefault(result.name, []).append(shown(result))
    form = (run.candidate or {}).get("form", {})
    # Either a change from before changes were saved by themselves, or an earlier version.
    do = "restore" if "number" in form else "setup"
    return {
        "agent": one.name,
        "run": _run(visitor, run),
        "tests": [
            {
                "name": name,
                "is_there": name in there,
                # As it is comes before what it would be.
                "results": sorted(some, key=lambda each: (each["side"] != NOW, each["place"])),
            }
            for name, some in by_name.items()
        ],
        # To save what was tried, by the form that it came from.
        "save": [["do", do], *([key, value] for key, some in form.items() for value in some)]
        if form
        else [],
        "earlier": form["number"][0] if form.get("number") else "",
        "agreed": agreement[0] if agreement else 0,
        "rated": agreement[1] if agreement else 0,
    }


def _suggestions(
    visitor: Visitor,
    waiting: Sequence[Made],
    decided: Sequence[Made],
    findings: Sequence[Finding],
    days: int,
) -> Data:
    def shown(one: Made) -> Data:
        link = f"/conversations/{one.thread_id}?run={one.source}" if one.thread_id else ""
        return {
            "id": str(one.id),
            "kind": one.kind,
            "title": SUGGESTED[one.kind].format(name=one.target),
            "shown": show_hidden(one.shown),
            "why": show_hidden(one.why),
            "status": one.status,
            "result": show_hidden(one.result) if one.status == "failed" and one.result else "",
            "at": when(one.created_at, visitor),
            "decided_at": when(one.decided_at, visitor) if one.decided_at else "",
            "link": link,
            "is_from_team": one.source is None,
        }

    return {
        "waiting": [shown(one) for one in waiting],
        "decided": [shown(one) for one in decided],
        "findings": [
            {
                "about": one.about or "loop itself",
                "text": one.text,
                "at": when(one.created_at, visitor),
            }
            for one in findings
        ],
        "days": days,
    }


def _skill(visitor: Visitor, row: SkillRow) -> Data:
    return {
        "name": row.name,
        "description": row.description,
        "problem": row.problem,
        "agents": row.agents,
        "saved_by": row.saved_by,
        "saved_at": when(row.saved_at, visitor) if row.saved_at else "",
        "text": row.text,
        "seen": row.seen,
        "files": [{"path": path, "size": _size(one.size)} for path, one in row.files.items()],
        "left_out": list(row.left_out),
        "license": row.header.license,
        "compatibility": row.header.compatibility,
        "metadata": [{"name": k, "value": v} for k, v in row.header.metadata.items()],
        "allowed_tools": list(row.header.allowed_tools),
        "brings_code": row.brings_code,
    }


def _size(of: int) -> str:
    if of < 1_000:
        return f"{of} B"
    return f"{of / 1_000:.0f} KB" if of < 1_000_000 else f"{of / 1_000_000:.1f} MB"


def _skills(visitor: Visitor, rows: Sequence[SkillRow]) -> Data:
    left_out = {"text": "", "files": [], "left_out": [], "metadata": []}
    return {"skills": [{**_skill(visitor, row), **left_out} for row in rows]}


def _plugin(visitor: Visitor, row: PluginRow) -> Data:
    plugin, there = row.plugin, row.installed
    return {
        "name": plugin.name,
        "title": show_hidden(plugin.title),
        "about": show_hidden(plugin.about),
        "version": show_hidden(plugin.version),
        "added_by": row.added_by,
        "installed_by": there.installed_by if there else "",
        "installed_at": when(there.installed_at, visitor) if there else "",
        "is_newer": row.is_newer,
        "has_agents": bool(there and any(there.has.agents.values())),
        "steps": [
            {"kind": one.kind, "text": to_you(one.text), "service": one.service}
            for one in row.steps
        ],
        # Nobody should agree to what they cannot see.
        "text": show_hidden(row.text),
        "questions": [
            {"key": one.key, "ask": show_hidden(one.ask), "optional": one.optional}
            for one in (row.other or plugin).questions
            if not (there and there.answers.get(one.key))
        ],
    }


def _plugins(visitor: Visitor, rows: Sequence[PluginRow]) -> Data:
    left_out = {"text": "", "questions": []}
    return {"plugins": [{**_plugin(visitor, row), **left_out} for row in rows]}


def _people(visitor: Visitor, people: Sequence[Colleague], roles: Mapping[str, str]) -> Data:
    return {
        "people": [
            {
                "person": one.person,
                "role": one.role,
                "given_by": one.given_by,
                "last_at": when(one.last_at, visitor) if one.last_at else "",
            }
            for one in people
        ],
        "roles": [
            {"value": role, "label": role.capitalize(), "may": may} for role, may in roles.items()
        ],
    }


def _settings(
    visitor: Visitor,
    house: House,
    tab: str,
    notes: Sequence[Note],
    booked: Sequence[Schedule],
    keys: Sequence[Key],
    new_key: str,
) -> Data:
    return {
        "wishes": house.itself.wishes,
        "skills": _choices(house.skills, visitor.is_admin),
        "limits": [
            {"name": one.name, "what": one.what, "now": one.now, "default": one.default}
            for one in house.limits
        ],
        "model": house.model,
        "own_model": house.own_model,
        "default_model": house.default_model,
        "models": house.models,
        "about_models": house.about_models,
        "seen": house.seen,
        "tab": tab,
        "notes": [
            {
                "id": str(note.id),
                "text": note.text,
                "is_learned": note.source != "told",
                "at": when(note.created_at, visitor),
            }
            for note in notes
        ],
        "booked": [
            {
                "id": str(one.id),
                "task": one.task,
                "next_at": when(one.next_at, visitor),
                "repeats": schedule(one.cron, one.timezone) if one.cron else "",
            }
            for one in booked
        ],
        "keys": [
            {
                "id": str(one.id),
                "name": one.name,
                "read_only": one.read_only,
                "expires_at": when(one.expires_at, visitor),
                "last_used_at": when(one.last_used_at, visitor) if one.last_used_at else "",
            }
            for one in keys
        ],
        "key_days": list(DAYS),
        "new_key": new_key,
    }


def _connected(link: Connected) -> Data:
    on = [tool for tool in link.tools if tool.mode != OFF]
    return {
        "name": link.connection.name,
        "title": link.title,
        "about": link.about,
        "group": link.group,
        "is_own": link.is_own,
        "can_go": link.can_go,
        "is_ready": link.is_ready,
        "url": link.connection.url,
        "links_to": link.connection.links_to or "",
        "added_by": link.connection.added_by,
        "how": link.connection.sign_in,
        "sign_in": link.sign_in,
        "agents": link.agents,
        "on": len(on),
        "changed": [tool.name for tool in link.tools if tool.has_changed],
    }


def _connections(
    visitor: Visitor, links: Sequence[Connected], accounts: Sequence[Account], code: Data | None
) -> Data:
    return {
        "connections": [_connected(link) for link in links],
        "accounts": [_account(visitor, one) for one in accounts],
        "code": code,
    }


def _account(visitor: Visitor, one: Account) -> Data:
    return {
        "service": one.service,
        "name": one.name,
        "about": one.about,
        "how": one.how,
        "account": one.account,
        "connected_at": when(one.connected_at, visitor) if one.connected_at else "",
        "problem": one.problem,
    }


def _connection(visitor: Visitor, link: Connected, mine: Account | None, redirect: str) -> Data:
    modes = [{"value": OFF, "label": "Off"}]
    modes += [
        {"value": mode, "label": text.capitalize()}
        for mode, text in MODES.items()
        if mode in link.modes
    ]
    return {
        **_connected(link),
        "problem": link.problem,
        "mine": _account(visitor, mine) if mine else None,
        "redirect": redirect if visitor.is_admin else "",
        "modes": modes,
        "warnings": WARNINGS,
        "tools": [
            {
                "name": tool.name,
                "title": show_hidden(tool.title),
                "about": show_hidden(tool.about),
                "mode": tool.mode,
                "set_by": tool.set_by,
                "only_reads": tool.only_reads,
                "has_changed": tool.has_changed,
                "is_there": tool.is_there,
                "takes": show_hidden(tool.takes),
                "seen": tool.seen,
            }
            for tool in link.tools
        ],
    }


def _waiting(
    visitor: Visitor,
    asked: Sequence[Question],
    wants: Sequence[CustomAgent],
    offer: tuple[Review, str] | None,
) -> Data:
    return {
        "asked": [
            {
                "id": str(one.id),
                "run": str(one.run_id),
                "agent": one.agent,
                "question": one.question,
                # Nobody should agree to what they cannot see.
                "text": show_hidden(one.text),
                "at": when(one.at, visitor),
                "link": f"/conversations/{one.thread_id}?run={one.turn}",
            }
            for one in asked
        ],
        "wants": [
            {"name": agent.name, "saved_by": agent.saved_by, "version": str(agent.version)}
            for agent in wants
        ],
        "offer": {"text": show_hidden(offer[0].text), "seen": offer[1]} if offer else None,
    }


def _work_item(visitor: Visitor, item: WorkItem) -> Data:
    return {
        "number": item.number,
        "objective": item.objective,
        "agent": item.agent or ITSELF,
        "owner": item.owner,
        "about": item.about,
        "state": item.state,
        "is_overdue": item.is_overdue,
        "waiting_for": item.waiting_for,
        "due": when(item.due_at, visitor) if item.due_at else None,
        "closed_at": when(item.closed_at, visitor) if item.closed_at else None,
    }


def _work(visitor: Visitor, items: Sequence[WorkItem], closed: bool) -> Data:
    return {"items": [_work_item(visitor, one) for one in items], "closed": closed}


# What an entry in the history of a work item is called.
HAPPENED = {
    "opened": "Opened",
    "asked_again": "Asked for again",
    "noted": "Noted",
    "notice": "Notice from a program",
    "told": "Written",
    "done": "Closed as done",
    "dropped": "Given up",
    "reopened": "Opened again",
}


def _one_work_item(visitor: Visitor, item: WorkItem, history: Sequence[WorkEvent]) -> Data:
    def by(one: WorkEvent) -> str:
        agent = (one.agent or ITSELF) if one.is_run else ""
        if agent and one.person:
            return f"{agent}, confirmed by {one.person}"
        return agent or one.person or ""

    return {
        **_work_item(visitor, item),
        "done_when": item.done_when,
        "is_mine": item.owner == visitor.person,
        "created_at": when(item.created_at, visitor),
        "history": [
            {
                "what": f"Notice from {one.sender}" if one.sender else HAPPENED[one.kind],
                "at": when(one.at, visitor),
                "by": by(one),
                "text": one.text,
                "waiting_for": one.waiting_for,
                "link": f"/conversations/{one.thread_id}?run={one.turn}" if one.turn else None,
            }
            for one in reversed(history)
        ],
    }


def _leave(visitor: Visitor, link: str) -> Data:
    return {"link": link}


def _note(visitor: Visitor | None, title: str, text: str) -> Data:
    return {"title": title, "text": text}


def _sign_in(visitor: None, text: str, link: str) -> Data:
    return {"text": text, "link": link}


VIEWS: dict[str, Callable[..., Data]] = {
    "health": _health,
    "conversations": _conversations,
    "conversation": _conversation,
    "agents": _agents,
    "agent": _agent,
    "review": _review,
    "goals": _goals,
    "goal": _goal,
    "evals": _evals,
    "agent_evals": _agent_evals,
    "eval": _eval,
    "eval_run": _eval_run,
    "suggestions": _suggestions,
    "skills": _skills,
    "skill": _skill,
    "plugins": _plugins,
    "plugin": _plugin,
    "people": _people,
    "settings": _settings,
    "connections": _connections,
    "connection": _connection,
    "waiting": _waiting,
    "work": _work,
    "work_item": _one_work_item,
    "leave": _leave,
    "note": _note,
    "sign_in": _sign_in,
}


def payload(name: str, visitor: Visitor | None, values: Mapping[str, Any]) -> Data:
    """A page as the browser gets it."""
    who = visitor and {
        "person": visitor.person,
        "is_admin": visitor.is_admin,
        "timezone": visitor.timezone.key,
        # Goes along with each form. See forms.py.
        "key": visitor.form_key,
        "looks": visitor.looks,
    }
    return {"page": name, "visitor": who, "data": VIEWS[name](visitor, **values)}
