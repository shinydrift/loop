"""What happened in each conversation, step by step, for the pages.

Everything comes from the record that the server keeps anyway: runs, their events and the actions
that waited for a yes. An admin can see all of it, and everyone else what was done for them. Work
that loop does for itself, such as on notes, has a list of its own.
"""

import ast
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg_pool import AsyncConnectionPool

from loop_server.asking import SENDER
from loop_server.given import Given, files_with
from loop_server.guard import connection_of
from loop_server.memory import DREAMER, GOAL_CHECKER, LEARNER, TEAM_DREAMER, TIDIER, UPKEEP
from loop_server.services import service_of, title_of
from loop_server.slack_threads import HEADING
from loop_server.visits import Visitor
from loop_server.wording import label, lines

PAGE = 50
# Of one conversation. The newest count.
MAX_TURNS = 30
SECONDS = 20
SHOWS = ("all", "failed", "waiting", "mine", "background")
ITSELF = "loop"
SCHEDULED = "Scheduled task, booked earlier in this conversation:\n"

# When a worker lets go of a run. In between, a run waits for a person, its turn or another try.
LET_GO = {
    *("waiting", "succeeded", "failed", "stopped"),
    *("retry_scheduled", "limit_reached", "released"),
}

_SEEN = """{0}.asked_by is null and {0}.purpose is null and {0}.agent <> all(%(upkeep)s)
           and (%(is_admin)s or {0}.requested_by = %(person)s)"""
# What loop does for itself. Some of that goes through what several people wrote.
_BACKGROUND = f"""({{0}}.purpose is not null or {{0}}.agent = any(%(upkeep)s))
           and (%(is_admin)s or {{0}}.requested_by = %(person)s
                and {{0}}.agent not in ('{TEAM_DREAMER}', '{GOAL_CHECKER}'))"""
NAME = "coalesce(a.name, case {0}.agent when 'assistant' then 'loop' else {0}.agent end)"
AGENT = """left join custom_agent_versions {1} on {0}.agent = 'custom:' || {1}.id
            left join custom_agents {2} on {2}.id = {1}.agent_id"""

_TURN = f"""
    select r.id, r.seq, r.thread_id, r.purpose, r.status, r.message, r.output, r.error,
           r.requested_by, r.created_at, r.finished_at, r.outside_text,
           coalesce(r.idempotency_key like 'slack:%%', false) as is_slack,
           {NAME.format("r")} as agent,
           e.id as email, e.sender, e.subject, e.draft, e.skip_reason, p.repository,
           p.number, p.title as pull_title,
           (r.purpose is not null or r.agent = any(%(upkeep)s)) as is_background,
           case when r.purpose is not null or r.agent = any(%(upkeep)s) then 'Background work'
                when e.id is not null then 'Email' when p.id is not null then 'Pull request'
                when r.schedule_id is not null or r.post_to is not null then 'Booked work'
                when r.idempotency_key like 'work:%%' then 'Work item'
                when r.idempotency_key like 'slack:%%' then 'Slack message' else 'API' end as began,
           r.finished_at is null and exists (
               select 1 from actions w join runs o on o.id = w.run_id
               where w.status = 'pending' and r.id in (o.id, o.asked_by)) as waits
    from runs r {AGENT.format("r", "v", "a")}
                left join emails e on e.run_id = r.id left join pull_requests p on p.run_id = r.id
"""

# The time in which a worker had each run, as worked() counts it, for a query that has those in
# "shown". What went on between the last sign of a worker that crashed and the next start is not
# known, so it is left out.
WORKED = """
    select run_id, sum(extract(epoch from until - created_at)) filter (where is_held) as seconds
    from (
        select e.run_id, e.created_at,
               lead(e.created_at) over w as until,
               coalesce(max(e.id) filter (where e.kind = 'started') over w, 0)
                 > coalesce(max(e.id) filter (where e.kind in ('waiting', 'succeeded', 'failed',
                     'stopped', 'retry_scheduled', 'limit_reached', 'released')) over w, 0)
                 and lead(e.kind) over w is distinct from 'started' as is_held
        from run_events e join shown on shown.id = e.run_id
        where shown.status in ('succeeded', 'failed')
        window w as (partition by e.run_id order by e.id)
    ) steps group by run_id
"""

# What each kind of work in the background is, by its purpose or its agent.
BACKGROUND = {
    "handover": "Hand a long conversation over to a new part",
    LEARNER: "Learn from how a draft was changed",
    TIDIER: "Tidy up notes",
    DREAMER: "Reread the day's conversations",
    TEAM_DREAMER: "Look for improvements for the team",
    "goals": "Read answers for a goal",
}
TOOLS = {
    "ask_agent": "Ask an agent",
    "run_python": "Run Python",
    "run_bash": "Run a command",
    "give_files": "Hand over files",
    "write_draft": "Write a draft",
    "skip_email": "Leave an email",
    "remember": "Remember a note",
    "forget": "Forget a note",
    "search_documents": "Search documents",
    "open_work_item": "Open a work item",
    "find_work_items": "Look up work items",
    "update_work_item": "Update a work item",
    "close_work_item": "Close a work item",
    "look_up_activity": "Look up what was done",
}


@dataclass(frozen=True)
class Turn:
    """One message, email, pull request or booked piece of work, and what came of it."""

    id: UUID
    seq: int
    thread_id: UUID
    title: str
    agent: str
    person: str | None
    began: str
    outcome: str
    # The same for programs, as it is in the queue.
    status: str
    waits: bool
    at: datetime
    asked: str
    answer: str
    # What they are written in: text, markdown or slack.
    asked_in: str
    answer_in: str
    # Whether links can be opened. An agent that read what others wrote can be made to put
    # something private into an address, as only_safe_links in pulls.py explains.
    has_links: bool
    files: list[Given]
    finished_at: datetime | None = None
    seconds: float = 0
    cost: float = 0


@dataclass
class Step:
    kind: str  # model, tool, agent, wait or problem
    name: str
    begin: datetime
    end: datetime
    depth: int = 0
    facts: list[tuple[str, str]] = field(default_factory=list)
    failed: bool = False
    # Whether it is still going on.
    is_open: bool = False
    left: float = 0
    width: float = 0
    seconds: float = 0

    def plain(self) -> dict[str, Any]:
        """Without when it was, for the pages and to be kept with the result of a test."""
        return {
            "kind": self.kind,
            "name": self.name,
            "depth": self.depth,
            "failed": self.failed,
            "is_open": self.is_open,
            "left": round(min(self.left, 99), 2),
            "width": round(self.width, 2),
            "seconds": self.seconds,
            "facts": [{"what": what, "text": text} for what, text in self.facts],
        }


@dataclass(frozen=True)
class Trace:
    turns: list[Turn]
    chosen: Turn
    steps: list[Step]
    waited: float
    has_more: bool


class Clock:
    """Counts only the time in which something was working, and stands still in between.

    Otherwise a yes that came the next morning would leave no room for anything else.
    """

    def __init__(self, spans: Iterable[tuple[datetime, datetime]]) -> None:
        self.spans: list[tuple[datetime, datetime]] = []
        for begin, end in sorted(spans):
            if self.spans and begin <= self.spans[-1][1]:
                self.spans[-1] = (self.spans[-1][0], max(end, self.spans[-1][1]))
            elif end > begin:
                self.spans.append((begin, end))

    def at(self, when: datetime) -> float:
        passed = (min(when, end) - begin for begin, end in self.spans if begin < when)
        return sum(passed, timedelta()).total_seconds()

    @property
    def total(self) -> float:
        return self.at(self.spans[-1][1]) if self.spans else 0


def worked(events: Sequence[dict[str, Any]], now: datetime | None = None):
    """From when to when workers had this run. now: only for one that is not over."""
    begin = last = None
    for event in events:
        at = event["created_at"]
        if event["kind"] == "started":
            if begin:  # The worker before crashed.
                yield begin, last
            begin = at
        elif event["kind"] in LET_GO and begin:
            yield begin, at
            begin = None
        last = at
    if begin:
        yield begin, now or last


class Traces:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def agents(self, visitor: Visitor) -> list[str]:
        """The names to choose from. An agent for somebody's email is that person's own."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select a.name from custom_agents a "
                "join custom_agent_versions v on v.agent_id = a.id where a.removed_at is null "
                "and v.seq = (select max(seq) from custom_agent_versions where agent_id = a.id) "
                "and (not v.watches_inbox or a.owner = %s or %s) order by a.name",
                (visitor.person, visitor.is_admin),
            )
            return [ITSELF, *(row["name"] for row in await cur.fetchall())]

    async def newest(
        self,
        visitor: Visitor,
        show: str = "all",
        agent: str | None = None,
        before: int | None = None,
    ) -> tuple[list[Turn], int | None]:
        """The newest turn of each conversation, and where the next page begins if there is one."""
        seen = _BACKGROUND if show == "background" else _SEEN
        # Of a conversation, only the newest turn. Of the background, each piece of work.
        is_newest = f"""not exists (select 1 from runs n where n.thread_id = r.thread_id
                              and n.seq > r.seq and {_SEEN.format("n")})"""
        query = f"""{_TURN}
            where {seen.format("r")} and ({"true" if show == "background" else is_newest})
              and (%(before)s::bigint is null or r.seq < %(before)s)
              and (%(show)s <> 'failed' or r.status = 'failed')
              and (%(show)s <> 'mine' or r.requested_by = %(person)s)
              and (%(show)s <> 'waiting' or r.finished_at is null and exists (
                   select 1 from actions w join runs o on o.id = w.run_id
                   where w.status = 'pending' and r.id in (o.id, o.asked_by)))
              and (%(agent)s::text is null or {NAME.format("r")} = %(agent)s or exists (
                   select 1 from runs o {AGENT.format("o", "ov", "oa")}
                   where o.asked_by = r.id and oa.name = %(agent)s))
            order by r.seq desc limit {PAGE + 1}"""
        values = {"show": show, "agent": agent, "before": before, **_who(visitor)}
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(f"set local statement_timeout = '{SECONDS}s'")
            rows = await (await conn.execute(query, values)).fetchall()
            more = rows[PAGE - 1]["seq"] if len(rows) > PAGE else None
            return await _turns(conn, rows[:PAGE]), more

    async def read(self, visitor: Visitor, thread: UUID, chosen: UUID | None) -> Trace | None:
        """None if there is no such conversation, or nothing in it that they may see."""
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(f"set local statement_timeout = '{SECONDS}s'")
            # Work in the background stands alone, and is not among what was said.
            for only in (f"r.id = %(run)s and {_BACKGROUND}", _SEEN):
                cur = await conn.execute(
                    f"{_TURN} where r.thread_id = %(thread)s and {only.format('r')} "
                    f"order by r.seq desc limit {MAX_TURNS + 1}",
                    {"thread": thread, "run": chosen, **_who(visitor)},
                )
                if rows := await cur.fetchall():
                    break
            if not rows:
                return None
            turns = await _turns(conn, rows[:MAX_TURNS])
            turn = next((turn for turn in turns if turn.id == chosen), turns[0])
            steps = await steps_of(conn, turn.id)
        waited = Clock((step.begin, step.end) for step in steps if step.kind == "wait").total
        return Trace(turns[::-1], turn, steps, waited, len(rows) > MAX_TURNS)

    async def file(self, visitor: Visitor, id: UUID) -> tuple[str, bytes] | None:
        """The name and content of a file that came with an answer they may see."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select f.name, f.data from given_files f join runs g on g.id = f.run_id "
                "join runs r on r.id = coalesce(g.asked_by, g.id) "
                f"where f.id = %(file)s and {_SEEN.format('r')}",
                {"file": id, **_who(visitor)},
            )
            row = await cur.fetchone()
        return (row["name"], row["data"]) if row else None


def _who(visitor: Visitor) -> dict[str, Any]:
    return {"person": visitor.person, "is_admin": visitor.is_admin, "upkeep": list(UPKEEP)}


async def texts(conn, runs: Sequence[UUID]) -> list[tuple[UUID, str, str]]:
    """What came in and what was answered, as the conversations show it."""
    values = {"ids": list(runs), "upkeep": list(UPKEEP)}
    cur = await conn.execute(f"{_TURN} where r.id = any(%(ids)s)", values)
    return [(row["id"], _asked(row), _answer(row)) for row in await cur.fetchall()]


async def steps_of(conn, run_id: UUID) -> list[Step]:
    """What happened in one run, and in those of the agents that it asked."""
    runs = {row["id"]: row for row in await _with_asked(conn, run_id)}
    cur = await conn.execute(
        "select run_id, created_at, kind, detail, cost_usd from run_events "
        "where run_id = any(%s) order by id",
        (list(runs),),
    )
    for event in await cur.fetchall():
        runs[event["run_id"]]["events"].append(event)
    cur = await conn.execute(
        "select id, preview, result, decided_by, note from actions where run_id = any(%s)",
        (list(runs),),
    )
    actions = {str(row["id"]): row for row in await cur.fetchall()}
    return _steps(runs, run_id, actions, datetime.now(UTC))


async def _with_asked(conn, run_id: UUID) -> list[dict[str, Any]]:
    cur = await conn.execute(
        f"select r.id, r.message, r.output, r.error, r.finished_at, {NAME.format('r')} as agent "
        f"from runs r {AGENT.format('r', 'v', 'a')} where %s in (r.id, r.asked_by)",
        (run_id,),
    )
    return [{**row, "events": []} for row in await cur.fetchall()]


async def _turns(conn, rows: Sequence[dict[str, Any]]) -> list[Turn]:
    """With how long each took and what it cost, together with the agents that it asked."""
    ids = [row["id"] for row in rows]
    cur = await conn.execute(
        "select r.id, coalesce(sum(e.cost_usd), 0) as cost "
        "from runs r join run_events e on e.run_id = r.id "
        "where r.id = any(%(ids)s) or r.asked_by = any(%(ids)s) group by 1",
        {"ids": ids},
    )
    costs = {row["id"]: float(row["cost"]) for row in await cur.fetchall()}
    cur = await conn.execute(
        "select r.id, coalesce(r.asked_by, r.id) as turn, r.finished_at, e.kind, e.created_at "
        "from runs r join run_events e on e.run_id = r.id "
        "where r.id = any(%(ids)s) or r.asked_by = any(%(ids)s) order by e.id",
        {"ids": ids},
    )
    runs: dict[UUID, list[dict[str, Any]]] = {}
    for event in await cur.fetchall():
        runs.setdefault(event["id"], []).append(event)
    now = datetime.now(UTC)
    spans: dict[UUID, list[tuple[datetime, datetime]]] = {id: [] for id in ids}
    spent = dict.fromkeys(ids, 0.0)
    for id, events in runs.items():
        turn = events[0]["turn"]
        spans[turn] += worked(events, None if events[0]["finished_at"] else now)
        spent[turn] += costs[id]
    files = await files_with(conn, ids)
    return [
        _turn(row, Clock(spans[row["id"]]).total, spent[row["id"]], files.get(row["id"], []))
        for row in rows
    ]


def _turn(row: dict[str, Any], seconds: float, cost: float, files: list[Given]) -> Turn:
    asked, answer = _asked(row), _answer(row)
    return Turn(
        id=row["id"],
        seq=row["seq"],
        thread_id=row["thread_id"],
        title=_title(row, asked),
        agent=row["agent"],
        person=row["requested_by"],
        began=row["began"],
        outcome=_outcome(row),
        status=row["status"],
        waits=row["waits"],
        at=row["created_at"],
        asked=asked,
        answer=answer,
        asked_in="text" if row["email"] else "slack" if row["is_slack"] else "markdown",
        answer_in="text" if row["status"] == "failed" else "markdown",
        has_links=not (row["outside_text"] or row["email"] or row["repository"]),
        files=files,
        finished_at=row["finished_at"],
        seconds=seconds,
        cost=cost,
    )


def _outcome(row: dict[str, Any]) -> str:
    if row["waits"]:
        return "Waiting for a yes"
    ended = {"succeeded": "Done", "failed": "Failed", "stopped": "Stopped"}
    return ended.get(row["status"], "In progress")


def _title(row: dict[str, Any], asked: str) -> str:
    if row["is_background"]:
        text = BACKGROUND.get(row["purpose"] or row["agent"], "Work for loop itself")
    elif row["email"]:
        text = f"Email: {row['subject']}" if row["subject"] else ""
    elif row["repository"]:
        text = f"{row['repository']}#{row['number']}: {row['pull_title']}"
    else:
        text = " ".join(asked.partition(HEADING)[0].split())
    return (text if len(text) <= 90 else f"{text[:90]}…") or "Deleted, as it is old"


def _asked(row: dict[str, Any]) -> str:
    message = row["message"]
    if row["email"] or row["repository"]:
        # What prompt() in email.py and pulls.py made: a line, and then JSON.
        try:
            read = json.loads(message.partition("\n")[2])
            if row["email"]:
                return f"From {read['from']}\n{read['subject']}\n\n{read['body']}"
            return f"By {read['author']}\n\n{read['description']}"
        except (ValueError, KeyError, TypeError):
            return message
    return without_sender(message).removeprefix(SCHEDULED)


def without_sender(message: str) -> str:
    found = SENDER.match(message)
    return message[found.end() :] if found else message


def _answer(row: dict[str, Any]) -> str:
    if row["status"] == "failed":
        return row["error"] or ""
    if row["email"] and (row["draft"] or row["skip_reason"]):
        why = f"No draft: {row['skip_reason']}" if row["skip_reason"] else ""
        return "\n\n".join(filter(None, (why, row["draft"])))
    return row["output"] or ""


def tool_name(tool: str) -> str:
    if connection := connection_of(tool):
        return f"{label(tool.removeprefix(connection)[2:])}, in {title_of(connection)}"
    if tool in TOOLS:
        return TOOLS[tool]
    service = service_of(tool)
    name = label(tool.removeprefix("loom_"))
    return f"{name}, in {service}" if service else name


def _values(logged: Any) -> str:
    """What a tool was asked for. The record has it as text, which can have been cut."""
    if isinstance(logged, str):
        try:
            logged = ast.literal_eval(logged)
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            return logged
    return (lines(logged) if isinstance(logged, dict) else str(logged)) or "nothing"


def _steps(
    runs: dict[UUID, dict[str, Any]], first: UUID, actions: dict[str, dict], now: datetime
) -> list[Step]:
    clock = Clock(
        span
        for run in runs.values()
        for span in worked(run["events"], None if run["finished_at"] else now)
    )
    steps = _of_run(runs, first, actions, now, 0)
    total = clock.total or 1
    for step in steps:
        begin, end = clock.at(step.begin), clock.at(step.end)
        step.left, step.seconds = begin / total * 100, end - begin
        step.width = step.seconds / total * 100
        if step.kind == "wait":
            step.seconds, step.width = (step.end - step.begin).total_seconds(), 0
    return steps


def _of_run(
    runs: dict[UUID, dict[str, Any]],
    id: UUID,
    actions: dict[str, dict],
    now: datetime,
    depth: int,
) -> list[Step]:
    run = runs[id]
    events = run["events"]
    over = run["finished_at"] or now
    steps: list[Step] = []
    inside: dict[int, list[Step]] = {}
    tools: list[tuple[dict[str, Any], Step]] = []
    waits: dict[str, Step] = {}
    handed_over = {
        event["detail"].get("call") for event in events if event["kind"] == "agent_asked"
    }

    def add(kind: str, name: str, begin: datetime, end: datetime, *facts, **more) -> Step:
        kept = [(what, str(text)) for what, text in facts if text not in (None, "")]
        steps.append(Step(kind, name, begin, end, depth, kept, **more))
        return steps[-1]

    for event in events:
        kind, detail, at = event["kind"], event["detail"], event["created_at"]
        if kind in ("model_call", "model_call_failed"):
            begin = at - timedelta(seconds=detail.get("seconds") or 0)
            if kind == "model_call_failed":
                add("model", "Model call failed", begin, at, ("Why", detail["error"]), failed=True)
                continue
            read, cached = detail["input_tokens"], detail.get("cached_tokens") or 0
            share = f", {cached / read:.0%} from the cache" if read else ""
            cost = f"${event['cost_usd']:.4f}" if event["cost_usd"] is not None else None
            facts = [("Model", detail.get("model")), ("Read", f"{read:,} tokens{share}")]
            facts += [("Wrote", f"{detail['output_tokens']:,} tokens"), ("Cost", cost)]
            add("model", "Model call", begin, at, *facts)
        elif kind == "tool_started":
            if detail.get("call") and _begun(tools, detail):
                continue  # Begun again after a crash.
            if detail["tool"] == "ask_agent" and handed_over & {None, detail.get("call")}:
                continue  # The agent that was asked is shown in its place.
            asked = ("Asked for", _values(detail["args"]))
            step = add("tool", tool_name(detail["tool"]), at, over, asked, is_open=True)
            tools.append((detail, step))
        elif kind in ("tool_finished", "tool_failed"):
            step = _begun(tools, detail)
            if step is None:
                continue
            step.end, step.is_open, step.failed = at, False, kind == "tool_failed"
            result = detail.get("error") or detail.get("result") or "nothing"
            step.facts.append(("Problem" if step.failed else "Got back", result))
        elif kind in ("tool_blocked", "tool_refused"):
            why = detail.get("reason") or "This agent may not use it."
            add("tool", tool_name(detail["tool"]), at, at, ("Not done", why), failed=True)
        elif kind == "agent_asked":
            asked = runs.get(UUID(detail["asked"]))
            if asked is None:
                continue
            answer = asked["output"] or asked["error"]
            facts = [("Asked", without_sender(asked["message"])), ("Answered", answer)]
            cost = sum(float(one["cost_usd"] or 0) for one in asked["events"])
            facts.append(("Cost", f"${cost:.2f}"))
            ended = asked["finished_at"]
            step = add("agent", asked["agent"], at, ended or now, *facts, is_open=ended is None)
            step.failed = bool(asked["error"])
            inside[len(steps)] = _of_run(runs, asked["id"], actions, now, depth + 1)
        elif kind == "approval_requested":
            action = actions.get(detail["action_id"]) or {}
            shown = (action.get("preview") or {}).get("text") or _values(detail["args"])
            facts = [("For", tool_name(detail["tool"])), ("Shown to the person", shown)]
            waits[detail["action_id"]] = add(
                "wait", "Waiting for a yes", at, over, *facts, is_open=run["finished_at"] is None
            )
        elif kind in ("approved", "rejected", "expired"):
            if step := waits.get(detail["action_id"]):
                step.name, step.end, step.is_open = "Waited for a yes", at, False
                said = {"approved": "Yes", "rejected": "No", "expired": "None in time, so no"}[kind]
                by = detail.get("by")
                step.facts.append(("Answer", f"{said}, by {by}" if by else said))
                if detail.get("note"):
                    step.facts.append(("They said", detail["note"]))
        elif kind in ("failed", "retry_scheduled", "limit_reached", "slack_refused", "stopped"):
            name = {
                "failed": "Failed",
                "retry_scheduled": "Failed, and tried again",
                "limit_reached": "Reached a limit, and went on later",
                "slack_refused": "Slack refused the message",
                "stopped": "Stopped",
            }[kind]
            add("problem", name, at, at, ("Why", detail.get("error")), failed=kind != "stopped")
    if run["finished_at"]:
        # A tool that ended without a word was cut off, or waited for something and began again.
        for _, step in tools:
            if step.is_open:
                step.is_open, step.end = False, step.begin
                step.facts.append(("Got back", "Nothing, as it was interrupted"))
    _name_model_calls(steps, bool(run["output"]))
    return [one for place, step in enumerate(steps, 1) for one in (step, *inside.get(place, ()))]


def _begun(tools: list[tuple[dict[str, Any], Step]], detail: dict[str, Any]) -> Step | None:
    """The step that this is the end of. Older records do not say which call it was."""
    for begun, step in tools:
        if step.is_open and all(begun.get(key) == detail.get(key) for key in ("tool", "call")):
            return step
    return None


def _name_model_calls(steps: list[Step], has_answer: bool) -> None:
    """Say what the model did, which the steps after it show."""
    call, chose = None, []
    for step in [*steps, None]:
        if step and (step.kind != "model" or step.failed):
            if step.kind in ("tool", "agent"):
                chose.append(step.name)
            elif step.kind == "wait":
                chose.append(dict(step.facts)["For"])
            continue
        if call and chose:
            call.name = f"Model chose: {', '.join(dict.fromkeys(chose))}"
        elif call and step is None and has_answer:
            call.name = "Model wrote the answer"
        call, chose = step, []
