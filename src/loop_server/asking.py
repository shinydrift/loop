"""Lets the assistant ask the agents that people made, so that nobody has to know which there are.

The question becomes a run of its own, for the same person, with the asked agent's own tools and
rules, and the run that asked waits for its answer without keeping a worker busy. Only the assistant
has the tool for it, so questions cannot go round in circles. What the two runs share is in db.py
(RunQueue.ask) and services.py (make_private).
"""

import re

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from langgraph.types import interrupt

from loop_server.custom import CustomAgent, CustomAgents
from loop_server.db import CannotAsk, Run, RunQueue, note_outside_text
from loop_server.guard import Access, current_run_id

ACCESS = {"ask_agent": Access.ALLOW}

# The errors that are written for people. Others can hold internal details.
TOLD = ("SpendCapReached", "AgentRemoved", "OthersAccess")

# As slack.sender_line writes it. It has the timezone, which the agent may need.
SENDER = re.compile(r"From [^\n]*, timezone [^\n]*\):\n")


async def whom_to_ask(agents: CustomAgents) -> str:
    """What the assistant is told with each message, or nothing.

    Only names, tools and skills. The instructions are what other people wrote, and could be meant
    to steer whoever reads them.
    """
    found = [agent for agent in await agents.all() if can_be_asked(agent)]
    lines = [f"- {agent.name} ({_has(agent)})" for agent in found]
    return "\n\nAgents you can ask, with their tools:\n" + "\n".join(lines) if lines else ""


def _has(agent: CustomAgent) -> str:
    skills = f"; skills: {', '.join(agent.skills)}" if agent.skills else ""
    return (", ".join(agent.tools) or "no tools") + skills


def can_be_asked(agent: CustomAgent) -> bool:
    # One that watches repositories only summarises pull requests.
    return not agent.watches


def asking_tools(queue: RunQueue, agents: CustomAgents) -> list[BaseTool]:
    @tool
    async def ask_agent(name: str, question: str, runtime: ToolRuntime) -> str:
        """Ask one of the agents that people made, and get its answer.

        Args:
            name: The agent's name.
            question: All it needs to know, as it sees nothing of this conversation. Keep the
                person's own words where you can, and leave out what is private and not needed.
        """
        run_id = current_run_id(runtime)
        # First, as the agent can have been changed or removed since it was asked.
        asked = await queue.asked(run_id, runtime.tool_call_id, name, question)
        if asked is None:
            agent = await agents.named(name)
            if agent is None or not can_be_asked(agent):
                return "There is no agent with that name that can be asked."
            sender = SENDER.match((await queue.get(run_id)).message)
            message = (sender[0] if sender else "") + question
            try:
                asked = await queue.ask(
                    run_id, runtime.tool_call_id, name, question, message, agent.key
                )
            except CannotAsk as error:
                return f"Not asked: {error}"
        if asked.finished_at is None:
            # Ends this attempt. The run comes back here once the other one is over.
            interrupt({"asked": str(asked.id)})
        if asked.outside_text:
            async with queue.pool.connection() as conn:
                await note_outside_text(conn, run_id)
        return _answer(asked)

    return [ask_agent]


def _answer(asked: Run) -> str:
    if asked.status == "succeeded":
        return asked.output or "It gave no answer."
    if asked.status == "stopped":
        return "It was stopped before it could answer."
    kind, _, text = (asked.error or "").partition(": ")
    return f"It could not answer. {text if kind in TOLD else 'Something went wrong.'}"
