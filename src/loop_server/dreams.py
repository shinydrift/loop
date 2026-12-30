"""Rereads each person's conversations at night, for what would make the next ones better.

An agent gets what the person and loop wrote since the last time, and can only write suggestions
down. See suggestions.py for what happens to them, and dream.md for what it looks for.

Text from others could be meant to steer it, such as an email, a pull request or a document. So of a
conversation that holds any, it gets only what the person wrote.

A second step works for each admin, with what the first brought up: problems with shared things that
people could not change themselves, and what became of suggestions. It never gets a conversation.
"""

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from loop_server.goals import Goals
from loop_server.health_limits import Limits
from loop_server.memory import DREAMER, TEAM_DREAMER, start_upkeep
from loop_server.slack_threads import HEADING
from loop_server.standing import MISSED, Standing, in_words, since
from loop_server.suggestions import SUGGESTION, Suggestion, Suggestions, in_short

INSTRUCTIONS = (files("loop_server") / "dream.md").read_text()
TEAM_INSTRUCTIONS = (files("loop_server") / "dream_team.md").read_text()

# In the person's own timezone. The one for admins comes when most of the others are done.
HOUR, TEAM_HOUR = 3, 5
# About 15,000 tokens. The newest go first.
MAX_NEW = 60_000
MAX_MESSAGE = 4_000
# What they wrote in the days before, to see what comes back.
DAYS_BEFORE = 7
MAX_BEFORE = 10_000
MAX_BEFORE_MESSAGE = 300
# Whoever leaves so many suggestions unanswered gets no more until they expire.
MAX_WAITING = 6
MAX_EARLIER = 60
# For admins: how far back findings and what became of suggestions go, and how many of each.
TEAM_DAYS = 30
MAX_TEAM = 100

# As slack.sender_line writes it.
TIMEZONE = re.compile(r"From [^\n]*, timezone ([^\s)]+)\):\n")

LEFT_OUT = "(Left out, as others wrote part of what it is based on.)"

# What people wrote to loop or to an agent themselves. Not what a schedule, an email or a pull
# request started.
_THEIRS = """
    from runs r join slack_conversations c on c.thread_id = r.thread_id
    where r.idempotency_key like 'slack:%%' and r.requested_by is not null and r.message <> ''
      and r.purpose is null and r.finished_at is not null
"""


class Dreams:
    def __init__(self, suggestions: Suggestions) -> None:
        self.suggestions = suggestions
        self.pool: AsyncConnectionPool = suggestions.pool
        self.goals, self.limits = Goals(self.pool), Limits(self.pool)

    async def queue_dreams(self, now: datetime | None = None, only_for: str | None = None) -> int:
        """Once a night, start one for each person who wrote something since the last.

        only_for: the one person that the model may work for, if it is somebody's own plan.
        """
        now = now or datetime.now(UTC)
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"""
                select t.*, d.last, d.read_to from (
                    select r.requested_by as person, max(r.finished_at) as newest,
                           (array_agg(left(r.message, 400) order by r.seq desc))[1] as message
                    {_THEIRS} and r.finished_at > %(since)s and r.finished_at <= %(now)s
                      and (%(only)s::text is null or r.requested_by = %(only)s)
                    group by 1) t
                left join lateral (select max(created_at) as last,
                                          -- One that failed is made up for the next night.
                                          max(created_at) filter (where status = 'succeeded')
                                              as read_to from runs
                                   where agent = %(dreamer)s and requested_by = t.person) d
                          on true
                where t.newest > coalesce(d.read_to, '-infinity')
                  and (select count(*) from suggestions s
                       where s.person = t.person and s.status = 'waiting') < %(waiting)s
                """,
                {
                    "since": now - timedelta(days=DAYS_BEFORE),
                    "now": now,
                    "only": only_for,
                    "dreamer": DREAMER,
                    "waiting": MAX_WAITING,
                },
            )
            found = await cur.fetchall()
        queued = 0
        for row in found:
            zone = _zone(row["message"])
            here, last = now.astimezone(zone), row["last"]
            if here.hour < HOUR or (last and last.astimezone(zone).date() >= here.date()):
                continue
            message = await self._message(row["person"], row["read_to"], now)
            async with self.pool.connection() as conn, conn.transaction():
                key = f"dream:{row['person']}:{here.date()}"
                queued += bool(await start_upkeep(conn, DREAMER, row["person"], message, key))
        return queued

    async def queue_team_dreams(
        self, now: datetime | None = None, only_for: str | None = None
    ) -> int:
        """Once a night, start one for each admin if others ran into something new, or an agent
        misses a goal or a limit."""
        now = now or datetime.now(UTC)
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"""
                select a.person, d.last, d.read_to, exists (
                        select 1 from findings f
                        where f.created_at > coalesce(d.read_to, '-infinity')
                          and f.created_at > %(since)s) as is_new, (
                    select left(r.message, 400) {_THEIRS} and r.requested_by = a.person
                    order by r.seq desc limit 1) as message
                from roles a
                left join lateral (select max(created_at) as last,
                                          max(created_at) filter (where status = 'succeeded')
                                              as read_to from runs
                                   where agent = %(dreamer)s and requested_by = a.person) d
                          on true
                where a.role = 'admin' and (%(only)s::text is null or a.person = %(only)s)
                  and (select count(*) from suggestions s
                       where s.person = a.person and s.status = 'waiting') < %(waiting)s
                """,
                {
                    "since": now - timedelta(days=TEAM_DAYS),
                    "only": only_for,
                    "dreamer": TEAM_DREAMER,
                    "waiting": MAX_WAITING,
                },
            )
            found = await cur.fetchall()
        queued = 0
        for row in found:
            zone = _zone(row["message"])
            here, last = now.astimezone(zone), row["last"]
            if here.hour < TEAM_HOUR or (last and last.astimezone(zone).date() >= here.date()):
                continue
            missed = await self._missed(row["person"])
            if not row["is_new"] and not any(since(one, row["read_to"], now) for one in missed):
                continue
            message = await self._team_message(row["person"], now, missed)
            async with self.pool.connection() as conn, conn.transaction():
                key = f"team-dream:{row['person']}:{here.date()}"
                queued += bool(await start_upkeep(conn, TEAM_DREAMER, row["person"], message, key))
        return queued

    async def _missed(self, person: str) -> list[Standing]:
        found = [*await self.goals.look(person), *await self.limits.look(person)]
        return [one for one in found if one.state == MISSED]

    async def _team_message(
        self, admin: str, now: datetime, missed: Sequence[Standing] = ()
    ) -> str:
        begin = now - timedelta(days=TEAM_DAYS)
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select f.about, f.text, f.created_at, r.requested_by as person "
                "from findings f join runs r on r.id = f.run_id where f.created_at > %s "
                "order by f.seq desc limit %s",
                (begin, MAX_TEAM),
            )
            findings = await cur.fetchall()
            of = conn.cursor(row_factory=class_row(Suggestion))
            # Notes are about one person, so they are not for anyone else.
            await of.execute(
                f"""
                select {SUGGESTION} from suggestions s where kind <> 'note' and created_at > %s
                  -- Somebody's own email agent is theirs alone to see.
                  and not exists (
                      select 1 from custom_agents a
                      join custom_agent_versions v on v.agent_id = a.id
                      where s.version in (v.id::text, a.id::text)
                        and v.watches_inbox and a.owner <> %s)
                order by seq desc limit %s
                """,
                (begin, admin, MAX_TEAM),
            )
            became = await of.fetchall()
        # Only to tell how many people it were. The numbers mean nothing the next night.
        people = list(dict.fromkeys(row["person"] for row in findings))
        lines = [
            f"- {row['created_at']:%Y-%m-%d}, person {people.index(row['person']) + 1}, "
            f"about {row['about'] or 'loop itself'}: {row['text']}"
            for row in findings
        ]
        parts = ["What people ran into, newest first:\n" + ("\n".join(lines) or "nothing")]
        if missed:
            parts.append(f"Goals and limits that agents miss:\n{in_words(missed)}")
        parts.append(await self._may_change(admin))
        if became:
            parts.append(
                f"Earlier suggestions for shared things, newest first:\n{in_short(became)}"
            )
        return "\n\n".join(parts)

    async def _message(self, person: str, read_to: datetime | None, now: datetime) -> str:
        week_ago = now - timedelta(days=DAYS_BEFORE)
        since = max(read_to or week_ago, week_ago)
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"""
                select r.id, r.seq, r.thread_id, r.created_at, r.message, r.output, r.status,
                       r.outside_text, c.channel, a.name as agent,
                       r.finished_at > %(since)s as is_new
                from runs r join slack_conversations c on c.thread_id = r.thread_id
                            left join custom_agent_versions v on r.agent = 'custom:' || v.id
                            left join custom_agents a on a.id = v.agent_id
                where r.id in (select r.id {_THEIRS} and r.requested_by = %(person)s
                                 and r.finished_at > %(from)s and r.finished_at <= %(now)s)
                order by r.seq desc
                """,
                {"person": person, "since": since, "from": week_ago, "now": now},
            )
            rows = await cur.fetchall()
            earlier = conn.cursor(row_factory=class_row(Suggestion))
            await earlier.execute(
                f"select {SUGGESTION} from suggestions where person = %s "
                "order by seq desc limit %s",
                (person, MAX_EARLIER),
            )
            suggested = await earlier.fetchall()
        new = _fit([row for row in rows if row["is_new"]], _whole, MAX_NEW)
        before = _fit([row for row in rows if not row["is_new"]], _line, MAX_BEFORE)
        # The messages of a conversation together, in the order in which the conversations began.
        began: dict[Any, int] = {}
        for row, _ in reversed(new):
            began.setdefault(row["thread_id"], len(began) + 1)
        new.sort(key=lambda item: (began[item[0]["thread_id"]], item[0]["seq"]))
        parts, shown = [f"This is about {person}. What is new, by conversation:"], None
        for row, text in new:
            if row["thread_id"] != shown:
                shown = row["thread_id"]
                place = "direct message" if row["channel"].startswith("D") else "in a channel"
                parts.append(f"Conversation {began[shown]}, {place}")
            parts.append(text)
        if before:
            lines = "\n".join(text for _, text in reversed(before))
            parts.append(f"What they asked in the days before, to see what comes back:\n{lines}")
        # Admins get theirs in the second step.
        if await self.suggestions.agents.roles.of(person) != "admin":
            if missed := await self._missed(person):
                parts.append(f"Goals and limits that their agents miss:\n{in_words(missed)}")
        parts.append(await self._may_change(person))
        if suggested:
            parts.append(f"Earlier suggestions, newest first:\n{in_short(suggested)}")
        return "\n\n".join(parts)

    async def _may_change(self, person: str) -> str:
        agents, skills = await self.suggestions.may_change(person)
        lines = [f"- agent {one.name} (tools: {', '.join(one.tools) or 'none'})" for one in agents]
        lines += [f"- skill {one.name}: {one.description}" for one in skills]
        if self.suggestions.admin and await self.suggestions.agents.roles.of(person) == "admin":
            lines.append("- new skills")
            wishes = (await self.suggestions.admin.itself()).wishes
            lines.append(
                f"- loop itself. What admins want from it now:\n{_quoted(wishes or 'none')}"
            )
        listed = "\n".join(lines) or "nothing, so only notes make sense"
        return f"What this person can change, besides notes about themselves:\n{listed}"


def _zone(message: str | None) -> ZoneInfo:
    found = TIMEZONE.match(message or "")
    try:
        return ZoneInfo(found[1] if found else "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _asked(row: dict[str, Any]) -> str:
    """What the person wrote, without what others did in the same Slack thread."""
    text = row["message"].partition(f"\n\n{HEADING}")[0]
    return text.partition("):\n")[2] or text if TIMEZONE.match(text) else text


def _whole(row: dict[str, Any]) -> str:
    who = f"The agent {row['agent']}" if row["agent"] else "loop"
    if row["outside_text"]:
        answer = LEFT_OUT
    elif row["status"] == "succeeded":
        answer = row["output"] or "(nothing)"
    else:
        answer = f"(No answer, as it {row['status']}.)"
    return (
        f"[{row['id']}] {row['created_at']:%Y-%m-%d %H:%M} UTC\nThey wrote:\n"
        f"{_quoted(_asked(row))}\n{who} answered:\n{_quoted(answer)}"
    )


def _line(row: dict[str, Any]) -> str:
    text = " ".join(_asked(row).split())[:MAX_BEFORE_MESSAGE]
    return f"- [{row['id']}] {row['created_at']:%Y-%m-%d}: {text}"


def _quoted(text: str) -> str:
    # A mark before each line, so that no message can pass for an answer.
    text = text if len(text) <= MAX_MESSAGE else f"{text[:MAX_MESSAGE]}…"
    return "\n".join(f"> {line}" for line in text.splitlines())


def _fit(rows: list[dict[str, Any]], show, room: int) -> list[tuple[dict[str, Any], str]]:
    """As many of the rows as there is room for, from the first on."""
    kept = []
    for row in rows:
        text = show(row)
        room -= len(text)
        if room < 0:
            break
        kept.append((row, text))
    return kept
