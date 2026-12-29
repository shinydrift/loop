"""What each page of the web application gets to show, as plain data.

The pages themselves are in web/, made with React and the components of shadcn/ui. A browser gets
nothing but what is named here. So a page can only show, and somebody can only find in it, what
these functions give away. Times, durations and amounts come as words, in the person's timezone.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from loop_server.between import Asked, Pair
from loop_server.desk import AS_IT_IS, Change, Choice, Page, Review, Row
from loop_server.goals import READ, Standing
from loop_server.health import Health
from loop_server.scores import EvalResult, EvalRun
from loop_server.scores import Standing as Score
from loop_server.suggestions import SUGGESTED, Finding, Made
from loop_server.traces import Trace, Turn
from loop_server.visits import Visitor
from loop_server.wording import show_hidden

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
    visitor: Visitor, health: Health, ranges: Mapping[int, str], days: int, agents, agent: str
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


def _conversation(visitor: Visitor, trace: Trace, chosen: int) -> Data:
    return {
        "turn": _turn(visitor, trace.chosen),
        "turns": [
            {**_turn(visitor, one), "asked": one.asked, "answer": one.answer} for one in trace.turns
        ],
        "has_more": trace.has_more,
        "waited": took(trace.waited) if trace.waited else "",
        "chosen": chosen,
        "steps": [
            {
                "kind": step.kind,
                "name": step.name,
                "depth": step.depth,
                "failed": step.failed,
                "is_open": step.is_open,
                "left": round(min(step.left, 99), 2),
                "width": round(step.width, 2),
                "time": took(step.seconds),
                "facts": [{"what": what, "text": text} for what, text in step.facts],
            }
            for step in trace.steps
        ],
    }


def _between(
    visitor: Visitor,
    pairs: Sequence[Pair],
    asked: Sequence[Asked],
    days: int,
    agent: str,
    agents: list[str],
    more: str | None,
    newest: str | None,
) -> Data:
    return {
        "days": days,
        "agent": agent,
        "agents": agents,
        "more": more,
        "newest": newest,
        "pairs": [
            {
                "asker": pair.asker,
                "agent": pair.agent,
                "times": pair.times,
                "failed": pair.failed,
                "typical": took(pair.typical),
                "cost": dollars(pair.cost),
            }
            for pair in pairs
        ],
        "asked": [
            {
                "asker": one.asker,
                "agent": one.agent,
                "person": one.person,
                "at": when(one.at, visitor),
                "outcome": one.outcome,
                "question": one.question,
                "answer": one.answer,
                "time": took(one.seconds) if one.seconds else "",
                "cost": dollars(one.cost),
                "link": f"/conversations/{one.thread_id}?run={one.turn}",
            }
            for one in asked
        ],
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
    team: Sequence[Row],
    built_in: Sequence[Row],
    can_add: bool,
    name: str,
    instructions: str,
    problem: str,
) -> Data:
    return {
        "team": [_row(row) for row in team],
        "built_in": [_row(row) for row in built_in],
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
        }
        for one in choices
        if can_change or one.is_on
    ]


def _agent(
    visitor: Visitor, one: Page, tab: str, all_days: Mapping[str, str], problem: str, text: str
) -> Data:
    agent, may = one.agent, one.row.can_change
    days = [{"value": "", "label": "Only when asked"}]
    if one.days == AS_IT_IS:
        days.append({"value": AS_IT_IS, "label": f"As it is: {agent.cron}"})
    days += [{"value": value, "label": label} for value, label in all_days.items()]
    return {
        **_row(one.row),
        "tab": tab,
        "problem": problem,
        "text": text,
        "is_built_in": agent.built_in is not None,
        "is_from_settings": agent.is_from_settings,
        "reads_strangers": agent.reads_strangers,
        "runs_as": agent.runner if agent.cron or agent.watches else "",
        "instructions": one.args["instructions"],
        "tools": _choices(one.tools, may),
        "skills": _choices(one.skills, may),
        "can_schedule": one.can_schedule and may,
        "days": one.days,
        "all_days": days,
        "time": one.time,
        "timezone": one.timezone,
        "full_model": one.row.model,
        "models": one.models,
        "default_model": one.default_model,
        "own_model": one.own_model,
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


def _review(
    visitor: Visitor, name: str, review: Review, form: Sequence[tuple[str, str]], tab: str
) -> Data:
    return {
        "name": name,
        "tab": tab,
        "title": review.title,
        "button": review.button,
        "text": review.text,
        "changes": _changes(review.changes),
        # What was sent, to send once more with a yes.
        "form": [[key, value] for key, value in form if key != "key"],
    }


def _goals(
    visitor: Visitor,
    standings: Sequence[Standing],
    subjects: Sequence[Any],
    measures: Mapping[str, str],
    most_usd: Any,
    problem: str,
    agent: str,
    measure: str,
    target: str,
    text: str,
) -> Data:
    return {
        "goals": [
            {
                "id": str(one.goal.id),
                "title": one.title,
                "agent": one.agent,
                "is_read": one.goal.measure == READ,
                "target": one.target,
                "now": one.shown,
                "state": one.state,
                "note": one.note,
                "read_at": when(one.read_at, visitor) if one.read_at else "",
                "misses": [
                    {
                        "reason": miss.reason,
                        "link": f"/conversations/{miss.thread_id}?run={miss.turn}",
                    }
                    for miss in one.misses
                ],
            }
            for one in standings
        ],
        "agents": [one.name for one in subjects],
        "measures": [{"value": value, "label": label} for value, label in measures.items()],
        "most_usd": dollars(float(most_usd)) if most_usd else None,
        "problem": problem,
        "form": {"agent": agent, "measure": measure, "target": target, "text": text},
    }


def _evals(
    visitor: Visitor,
    runs: Sequence[EvalRun],
    standings: Sequence[Score],
    chosen: EvalRun | None,
    results: Sequence[EvalResult],
    cases: list[str],
) -> Data:
    return {
        "standings": [
            {
                "agent": one.agent,
                "passed": one.passed,
                "cases": one.cases,
                "failing": one.failing,
            }
            for one in standings
        ],
        "runs": [
            {
                "id": str(run.id),
                "at": when(run.started_at, visitor),
                "model": _model(run.model),
                "judge": _model(run.judge),
                "passed": run.passed,
                "cases": run.cases,
                "void": run.void,
                "cost": dollars(run.cost_usd),
            }
            for run in runs
        ],
        "chosen": str(chosen.id) if chosen else None,
        "results": [
            {
                "name": one.name,
                "agent": one.agent,
                "outcome": one.outcome,
                "problems": one.problems,
                "met": one.met,
                "verdicts": [
                    {"goal": goal, "met": met, "reason": reason}
                    for goal, met, reason in one.verdicts
                ],
                "answer": one.answer,
            }
            for one in results
        ],
        "cases": cases,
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


def _note(visitor: Visitor | None, title: str, text: str) -> Data:
    return {"title": title, "text": text}


def _sign_in(visitor: None, text: str, link: str) -> Data:
    return {"text": text, "link": link}


VIEWS: dict[str, Callable[..., Data]] = {
    "health": _health,
    "conversations": _conversations,
    "conversation": _conversation,
    "between": _between,
    "agents": _agents,
    "agent": _agent,
    "review": _review,
    "goals": _goals,
    "evals": _evals,
    "suggestions": _suggestions,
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
    }
    return {"page": name, "visitor": who, "data": VIEWS[name](visitor, **values)}
