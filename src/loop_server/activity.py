"""What loop and its agents did for a person, for any question about it.

One record covers every email, pull request, message and scheduled run, and one tool filters, counts
and groups it. A new kind of work needs a part in _ACTIVITY, and a new question needs nothing.

The limits are in the record itself. It holds only what was done for the person who asks. And it
holds nothing that a person or a model wrote: no subjects, senders, titles, messages or answers. So
what strangers wrote cannot reach the assistant, which has tools, by this way.
"""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg.errors import QueryCanceled
from psycopg_pool import AsyncConnectionPool

from loop_server.email import CODE_REASONS, LITTLE_EDITING
from loop_server.guard import Access, current_run_id
from loop_server.memory import UPKEEP

ACCESS = {"look_up_activity": Access.ALLOW}

StartedBy = Literal[
    "email", "pull request", "message", "schedule", "work item", "assistant", "upkeep", "api"
]
Outcome = Literal[
    "draft saved",
    "draft not needed",
    "no reply needed",
    "skipped as automatic",
    "done",
    "failed",
    "stopped",
    "waiting for a yes",
    "in progress",
]
Group = Literal[
    "agent", "started_by", "outcome", "reason", "draft_use", "repository", "day", "week", "month"
]

MAX_GROUPS = 60
MAX_ITEMS = 40
SECONDS = 20

# What each word of Group stands for. Nothing else gets into the query.
GROUPS: dict[str, str] = {
    **{name: name for name in ("agent", "started_by", "outcome", "reason", "draft_use")},
    "repository": "split_part(pull_request, '#', 1)",
    **{
        name: f"to_char(date_trunc('{name}', at at time zone %(timezone)s), 'YYYY-MM-DD')"
        for name in ("day", "week", "month")
    },
}

# An error begins with its kind, a name from the code. What follows can hold anything.
_ERROR = "case when r.status <> 'succeeded' then split_part(r.error, ':', 1) end"
_RUN_OUTCOME = """case when r.status = 'succeeded' then 'done'
                       when r.status in ('failed', 'stopped') then r.status
                       when exists (select 1 from actions where run_id = r.id
                                    and status = 'pending') then 'waiting for a yes'
                       else 'in progress' end"""
_COST = "(select sum(cost_usd) from run_events where run_id = r.id)"

_COLUMNS = "at, started_by, agent, outcome, reason, draft_use, pull_request, seconds, cost"

_ACTIVITY = f"""
with activity as (
    select e.received_at as at, 'email' as started_by,
           -- One that was skipped as automatic, or from before agents had versions, names none.
           coalesce(a.name, (
               select i.name from custom_agents i join custom_agent_versions w on w.agent_id = i.id
               where i.owner = %(person)s and i.removed_at is null and w.watches_inbox
               limit 1), 'email') as agent,
           case when e.run_id is null then 'skipped as automatic'
                when e.filed_at is not null then 'draft saved'
                when r.status in ('failed', 'stopped') then r.status
                when r.status <> 'succeeded' then 'in progress'
                when e.skip_reason = any(%(code_reasons)s) then 'draft not needed'
                when e.skip_reason is not null then 'no reply needed'
                when e.draft is not null then 'in progress'
                else 'done' end as outcome,
           -- Not the reason that the agent gave, as it read a stranger's email.
           case when e.run_id is null or e.skip_reason = any(%(code_reasons)s) then e.skip_reason
                else {_ERROR} end as reason,
           case when e.filed_at is null then null
                when e.sent_match >= %(little)s then 'sent with little or no editing'
                when e.sent_match is not null then 'sent after more editing'
                else 'not sent so far' end as draft_use,
           null as pull_request,
           extract(epoch from r.finished_at - r.created_at) as seconds, {_COST} as cost
    from emails e join mailboxes m on m.address = e.mailbox left join runs r on r.id = e.run_id
                  left join custom_agent_versions v on r.agent = 'custom:' || v.id
                  left join custom_agents a on a.id = v.agent_id
    where coalesce(m.person, m.address) = %(person)s
    union all
    select r.created_at, 'pull request',
           coalesce(a.name, 'pull-requests'),
           {_RUN_OUTCOME}, {_ERROR}, null, p.repository || '#' || p.number,
           extract(epoch from r.finished_at - r.created_at), {_COST}
    from pull_requests p join runs r on r.id = p.run_id
                         left join custom_agent_versions v on r.agent = 'custom:' || v.id
                         left join custom_agents a on a.id = coalesce(v.agent_id, p.agent_id)
    -- Those that a token in the server's settings read, before this, may be nobody's own.
    where case when a.id is null then %(is_admin)s
               else coalesce(v.runs_as, v.saved_by, a.owner) = %(person)s end
    union all
    select r.created_at,
           case when r.purpose is not null or r.agent = any(%(upkeep)s) then 'upkeep'
                when r.asked_by is not null then 'assistant'
                when r.schedule_id is not null or r.post_to is not null then 'schedule'
                when r.idempotency_key like 'work:%%' then 'work item'
                when r.idempotency_key like 'slack:%%' then 'message'
                else 'api' end,
           coalesce(a.name, r.agent), {_RUN_OUTCOME}, {_ERROR}, null, null,
           extract(epoch from r.finished_at - r.created_at), {_COST}
    from runs r left join custom_agent_versions v on r.agent = 'custom:' || v.id
                left join custom_agents a on a.id = v.agent_id
    where r.requested_by = %(person)s and r.id <> %(run)s
      and not exists (select 1 from emails where run_id = r.id)
      and not exists (select 1 from pull_requests where run_id = r.id)
), found as materialized (
    select {_COLUMNS} from activity
    where at >= coalesce(%(since)s::timestamptz, '-infinity')
      and at < coalesce(%(until)s::timestamptz, 'infinity')
      and (%(agent)s::text is null or agent = %(agent)s)
      and (%(started_by)s::text is null or started_by = %(started_by)s)
      and (%(outcome)s::text is null or outcome = %(outcome)s)
)
"""
_SUMS = "count(*) as count, coalesce(sum(cost), 0) as cost, avg(seconds) as seconds"


class BadQuestion(Exception):
    """The record cannot be asked this. The message is meant for the agent."""


class Activity:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def look_up(
        self,
        run_id: UUID,
        timezone: str = "UTC",
        since: str | None = None,
        until: str | None = None,
        agent: str | None = None,
        started_by: StartedBy | None = None,
        outcome: Outcome | None = None,
        group_by: list[Group] | None = None,
        show_each: bool = False,
    ) -> str:
        try:
            zone = ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise BadQuestion(f"Unknown timezone: {timezone}") from None
        names = list(dict.fromkeys(group_by or []))
        if unknown := set(names) - set(GROUPS):
            raise BadQuestion(f"Cannot group by {', '.join(sorted(unknown))}.")
        values = {
            "run": run_id,
            "since": moment(since, zone),
            "until": moment(until, zone),
            "timezone": timezone,
            "agent": agent.strip().lower() if agent else None,
            "started_by": started_by,
            "outcome": outcome,
            "code_reasons": list(CODE_REASONS),
            "little": LITTLE_EDITING,
            "upkeep": list(UPKEEP),
        }
        try:
            total, groups, items = await self._find(values, names, show_each)
        except QueryCanceled:
            raise BadQuestion("That is too much to go through. Ask about a shorter time.") from None
        shown = [_period(values["since"], values["until"], zone), f"In all: {_sums(total)}"]
        if groups:
            shown.append(f"\nBy {', '.join(names)}:")
            shown += [
                f"{', '.join(row[f'g{i}'] or 'none' for i in range(len(names)))}: {_sums(row)}"
                for row in groups[:MAX_GROUPS]
            ]
            if len(groups) > MAX_GROUPS:
                shown.append("There are more groups, which are left out. Narrow the question.")
        if items:
            shown.append("\nOne by one, newest first:")
            shown += [_item(row, zone) for row in items[:MAX_ITEMS]]
            if len(items) > MAX_ITEMS:
                shown.append("Older ones are left out.")
        return "\n".join(shown)

    async def _find(
        self, values: dict[str, Any], names: list[str], show_each: bool
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(f"set local statement_timeout = '{SECONDS}s'")
            cur = await conn.execute(
                "select r.requested_by, p.role from runs r "
                "left join roles p on p.person = r.requested_by where r.id = %s",
                (values["run"],),
            )
            # From the run, so that no message can claim to be someone else.
            row = await cur.fetchone()
            person = row["requested_by"]
            if person is None:
                raise BadQuestion("It is not known who is asking, so there is nothing to show.")
            values |= {"person": person, "is_admin": row["role"] == "admin"}
            # Others may go on in this Slack thread. What was looked up stays with this person.
            await conn.execute(
                "update threads set private_to = %s where private_to is null "
                "and id = (select thread_id from runs where id = %s)",
                (person, values["run"]),
            )
            cur = await conn.execute(f"{_ACTIVITY} select {_SUMS} from found", values)
            total, groups, items = await cur.fetchone(), [], []
            if names and total["count"]:
                columns = ", ".join(f"{GROUPS[name]} as g{i}" for i, name in enumerate(names))
                places = ", ".join(str(i + 1) for i in range(len(names)))
                # Time in its order, and everything else with the most frequent first.
                in_time = any(name in ("day", "week", "month") for name in names)
                order = places if in_time else f"count desc, {places}"
                cur = await conn.execute(
                    f"{_ACTIVITY} select {columns}, {_SUMS} from found "
                    f"group by {places} order by {order} limit {MAX_GROUPS + 1}",
                    values,
                )
                groups = await cur.fetchall()
            if show_each and total["count"]:
                cur = await conn.execute(
                    f"{_ACTIVITY} select {_COLUMNS} from found "
                    f"order by at desc limit {MAX_ITEMS + 1}",
                    values,
                )
                items = await cur.fetchall()
        return total, groups, items


def moment(text: str | None, zone: ZoneInfo) -> datetime | None:
    """A date, or a date and time, on the clocks of a timezone."""
    if not text or not text.strip():
        return None
    try:
        found = datetime.fromisoformat(text.strip())
    except ValueError:
        raise BadQuestion("Write since and until as 2027-01-31 or 2027-01-31 09:00.") from None
    return (found if found.tzinfo else found.replace(tzinfo=zone)).astimezone(UTC)


def _period(since: datetime | None, until: datetime | None, zone: ZoneInfo) -> str:
    def shown(when: datetime) -> str:
        return f"{when.astimezone(zone):%a %d %b %Y %H:%M}"

    begin = f"from {shown(since)}" if since else "from the beginning"
    end = f"to {shown(until)}" if until else f"until now, {shown(datetime.now(UTC))}"
    return f"What was done for this person {begin} {end} ({zone.key})."


def _sums(row: dict[str, Any]) -> str:
    text = f"{row['count']}, ${row['cost']:.2f}"
    return text if row["seconds"] is None else f"{text}, {row['seconds']:.0f} seconds on average"


def _item(row: dict[str, Any], zone: ZoneInfo) -> str:
    parts = [f"{row['at'].astimezone(zone):%a %d %b %H:%M}", row["agent"]]
    parts += [f"started by {row['started_by']}", row["pull_request"], row["outcome"]]
    parts += [row["reason"], row["draft_use"]]
    if row["seconds"] is not None:
        parts.append(f"{row['seconds']:.0f} seconds")
    if row["cost"]:
        parts.append(f"${row['cost']:.2f}")
    return ", ".join(part for part in parts if part)


def activity_tools(activity: Activity) -> list[BaseTool]:
    @tool
    async def look_up_activity(
        runtime: ToolRuntime,
        timezone: str = "UTC",
        since: str | None = None,
        until: str | None = None,
        agent: str | None = None,
        started_by: StartedBy | None = None,
        outcome: Outcome | None = None,
        group_by: list[Group] | None = None,
        show_each: bool = False,
    ) -> str:
        """Look up what you and all agents did for this person: how much, when, how it ended, how
        long it took and what it cost. Also what agents did by themselves, such as with new emails.

        It always gives the total, and more with group_by or show_each. For "today" or "this week",
        call current_time first. Leave a filter out unless they ask for it.

        Args:
            timezone: IANA timezone of since, until and the answer. The person's own.
            since: From this date, or date and time, on: 2027-01-31 or 2027-01-31 09:00.
            until: Up to this date or time, without it. For one whole day, give the next day.
            agent: Only that of one agent, by its name. "assistant" is you.
            started_by: "email" and "pull request" are new ones that came in. "message" is one to
                you or an agent in Slack, "schedule" is booked work, "assistant" is a question that
                you asked an agent, and "upkeep" is work on notes, on long conversations and on
                suggestions.
            outcome: For an email, "draft saved", "no reply needed" (the agent decided so),
                "skipped as automatic" (such as newsletters, without a model), "draft not needed"
                (it was answered already, or a newer one came), or as for all: "done", "failed",
                "stopped", "waiting for a yes", "in progress".
            group_by: One or more, to count by. "reason" is why something was skipped or failed.
                "draft_use" is whether a draft was sent, and how much of it.
            show_each: True to see the newest ones one by one too.
        """
        try:
            return await activity.look_up(
                current_run_id(runtime),
                timezone,
                since,
                until,
                agent,
                started_by,
                outcome,
                group_by,
                show_each,
            )
        except BadQuestion as error:
            return f"Not looked up: {error}"

    return [look_up_activity]
