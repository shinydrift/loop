"""How people are asked before an agent does something, in Slack and in the web application."""

from typing import Any

from psycopg_pool import AsyncConnectionPool

from loop_server.custom import CHANGES_KNOWLEDGE, AgentRemoved, CustomAgents, warning
from loop_server.guard import connection_of
from loop_server.manage import what_changes
from loop_server.schedules import IN_REACH
from loop_server.services import CHANGE_PREFIX, service_of
from loop_server.wording import lines, value

# How a person is asked. The name of a tool means nothing to them.
QUESTIONS = {
    "save_agent": "shall I save this agent?",
    "remove_agent": "shall I remove this agent?",
    "change_agent": "shall I make this change?",
    "offer_email_change": "shall I suggest this to them?",
    "answer_email_offer": "is this right?",
    "change_limits": "shall I change the limits?",
    "choose_model": "shall I change the model?",
    "save_skill": "shall I save this skill, for every agent that has it?",
    "remove_skill": "shall I remove this skill?",
    "change_loop": "shall I save this, for everyone who talks to me?",
    "set_role": "shall I give this role?",
    "run_agent_as_me": "is this right?",
    "schedule_task": "shall I book this?",
    "cancel_schedule": "shall I cancel this?",
    "remember": "shall I remember this about you?",
    "forget": "shall I forget this about you?",
    "add_knowledge": "shall I save this for everyone who uses it?",
    "remove_knowledge": "shall I remove this for everyone who uses it?",
}


async def details_of(pool: AsyncConnectionPool, action: dict[str, Any]) -> str:
    """What exactly the person approves, as nobody should approve what they cannot see."""
    if action.get("preview"):
        return action["preview"]["text"]
    tool, args = action["tool"], dict(action["args"])
    if tool in ("save_agent", "schedule_task") and not (args.get("cron") or args.get("at")):
        args.pop("timezone", None)  # It only says how to read cron.
    shown = lines(args)
    agents = CustomAgents(pool)
    if tool in ("save_agent", "remove_agent"):
        existing = await agents.named(str(args.get("name", "")))
        saver = action["requested_by"]
        if existing:
            shown = what_changes(existing, tool, action["args"], saver)
        return shown + (warning(action["args"], saver) if tool == "save_agent" else "")
    if service := service_of(tool):
        try:
            maker = (await agents.of_run(action["agent"])).saved_by
        except AgentRemoved:
            return f"{shown}\n\nThis agent was removed in the meantime."
        return (
            f"{shown}\n\n{maker} wrote the instructions for this. If you approve, it can read "
            f"{service} with your access whenever you use it, until its instructions or its "
            "knowledge change."
        )
    if tool in CHANGES_KNOWLEDGE:
        return f"{shown}\n\nLoom's record of changes keeps the text, also after it is removed."
    async with pool.connection() as conn:
        if tool == "cancel_schedule":
            cur = await conn.execute(
                f"select task as text from schedules where {IN_REACH} and id::text = %(id)s",
                {"run": action["run_id"], "id": str(args.get("schedule_id")).lower()},
            )
        elif tool == "forget":
            if not action["channel"].startswith("D"):
                return f"{shown}\nI do not show the note here, as others would see it."
            cur = await conn.execute(
                "select text from notes where owner = %s and id::text = %s",
                (action["requested_by"], str(args.get("note_id"))),
            )
        else:
            return shown
        row = await cur.fetchone()
    return row["text"] if row else f"{shown}\nThere is no such entry."


def about_what(row: dict[str, Any]) -> str:
    """What a question is about that comes without a conversation. Strangers wrote parts of it."""
    if row["repository"]:
        what = f"the pull request {row['repository']} #{row['number']}, {value(row['title'][:200])}"
    else:
        what = f"the email from {value(row['sender'][:200])}, {value(row['subject'][:200])}"
    return f"{row['name'] or 'An agent'} asks this for {what}."


def question_for(tool: str) -> str:
    if tool.startswith(CHANGE_PREFIX):
        return "shall I make this change?"
    if connection := connection_of(tool):
        return f"may I use `{tool.removeprefix(connection)[2:]}` of {connection} with this?"
    if service := service_of(tool):
        return f"may I look this up in {service} with your access?"
    return QUESTIONS.get(tool) or f"may I use `{tool}` with this?"
