"""How agents stand against what people set for them: goals (goals.py) and limits
(health_limits.py)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from loop_server.custom import CustomAgents
from loop_server.traces import ITSELF

# What both look back on.
DAYS = 7
MET, MISSED, NO_DATA = "Met", "Missed", "No data yet"


@dataclass(frozen=True)
class Subject:
    """An agent that someone may change. Without an id, it is loop itself."""

    id: UUID | None
    name: str
    is_email: bool = False
    has_schedule: bool = False


async def subjects(agents: CustomAgents, person: str) -> list[Subject]:
    """Those that this person may change."""
    role = await agents.roles.of(person)
    found = [Subject(None, ITSELF)] if role == "admin" else []
    for agent in await agents.all():
        # Whoever has an inbox connected needs no role for its agent.
        is_theirs = agent.owner == person and (agent.watches_inbox or role != "member")
        if agent.is_shown_to(person) and (role == "admin" or is_theirs):
            found.append(Subject(agent.id, agent.name, agent.watches_inbox, bool(agent.cron)))
    return found


@dataclass(frozen=True)
class Miss:
    """An answer that did not do what the goal says."""

    reason: str
    thread_id: UUID
    turn: UUID
    # Whether text from others is in it, so that the reason could be meant to steer someone.
    outside_text: bool


@dataclass(frozen=True)
class Standing:
    """A goal or a limit, and how one agent does against it."""

    id: UUID
    agent_id: UUID | None
    agent: str
    title: str
    target: str
    # Empty if there is nothing to go by yet.
    now: str
    state: str
    note: str
    read_at: datetime | None = None
    misses: tuple[Miss, ...] = ()


def in_words(missed: Sequence[Standing]) -> str:
    """What is missed, for the model that looks for changes to suggest."""
    found = []
    for one in missed:
        found.append(f"- {one.agent}: {one.title} (target {one.target}, now {one.now}; {one.note})")
        # Nothing that a stranger could have written gets to a model that suggests changes.
        found += [f"  - {miss.reason}" for miss in one.misses if not miss.outside_text]
    return "\n".join(found)


def since(standing: Standing, at: datetime | None, now: datetime) -> bool:
    """Whether something missed is news since a time: it was read again, or that is a week ago."""
    if at is None or at < now - timedelta(days=DAYS):
        return True
    return standing.read_at is not None and standing.read_at > at


def plain(number: float) -> str:
    """Without zeros at the end."""
    return f"{number:,.2f}".rstrip("0").rstrip(".")
