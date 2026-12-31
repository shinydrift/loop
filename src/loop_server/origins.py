"""Who or what made a change in Loom, and why, for whoever hears of it or looks it up.

Loom keeps that with each change, whichever program made it, and tells it only to people who may see
all of the change. For changes that went through loop, loop also knows the conversation. It shows
that to nobody but the person who asked for the change there.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from loop_server.wording import value

# Loom writes a person as the one who vouches for them, and their name there.
VOUCHED = "loop#"


@dataclass(frozen=True)
class Origin:
    """What loop knows of a change that one of its runs made."""

    person: str | None
    agent: str | None
    # With the person. If loop asked the agent, that is the conversation with loop.
    thread_id: UUID
    turn: UUID

    def link(self, ui_url: str) -> str | None:
        return f"{ui_url}/conversations/{self.thread_id}?run={self.turn}" if ui_url else None


async def origins(conn: AsyncConnection, edits: Sequence[str | None]) -> dict[str | None, Origin]:
    """Of those of these changes that went through loop, by what Loom calls them."""
    cur = await conn.execute(
        "select e.edit_id, r.requested_by as person, a.name as agent, "
        "coalesce(asker.thread_id, r.thread_id) as thread_id, coalesce(asker.id, r.id) as turn "
        "from loom_edits e join runs r on r.id = e.run_id "
        "left join runs asker on asker.id = r.asked_by "
        "left join custom_agent_versions v on r.agent = 'custom:' || v.id "
        "left join custom_agents a on a.id = v.agent_id where e.edit_id = any(%s)",
        ([edit for edit in edits if edit],),
    )
    return {row.pop("edit_id"): Origin(**row) for row in await cur.fetchall()}


def in_words(source: Mapping[str, Any], origin: Origin | None, person: str, ui_url: str) -> str:
    """For this person. source: as Loom tells it."""
    text = _who(source, origin, person, ui_url)
    if reason := source.get("reason"):
        return f"{text} The reason given: {value(reason)}."
    # Said, so that no agent makes one up.
    return f"{text} No reason was given." if source.get("by") else text


def _who(source: Mapping[str, Any], origin: Origin | None, person: str, ui_url: str) -> str:
    program = source.get("program")
    if source["kind"] == "load":
        ran = f", which {value(program)} ran" if program else ""
        return f"It came with the data load {value(source.get('load') or 'without a name')}{ran}."
    if source["kind"] == "outside":
        return "Another program wrote it to the table, and Loom cannot tell which."
    if source["kind"] == "several":
        return "Several changes came together, so nobody can tell who made which."
    if origin and origin.person == person:
        through = f" through the agent {value(origin.agent)}" if origin.agent else ""
        link = origin.link(ui_url)
        where = f"[another conversation]({link})" if link else "another conversation"
        return f"{person}, the owner of this item, had it made{through} in {where}."
    if by := source.get("by"):
        return f"{value(by.removeprefix(VOUCHED))} made it."
    if program:
        return f"It was made through {value(program)}, and nobody was named."
    return "Loom does not say who made it."


async def with_origins(conn: AsyncConnection, answer: str, person: str, ui_url: str) -> str:
    """What Loom's list_object_changes answers, with what loop can add for this person."""
    try:
        found = json.loads(answer)
        sources = [one["source"] for one in found["changes"]]
    except (ValueError, KeyError, TypeError):
        return answer
    known = await origins(conn, [source.get("editId") for source in sources])
    for source in sources:
        if by := source.get("by"):
            source["by"] = by.removeprefix(VOUCHED)
        origin = known.get(source.get("editId"))
        if origin and origin.person == person:
            source["askedForByThisPerson"] = True
            source["agent"] = origin.agent
            source["conversation"] = origin.link(ui_url)
    return json.dumps(found, ensure_ascii=False)
