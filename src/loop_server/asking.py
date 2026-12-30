"""Lets the assistant ask the agents that people made, so that nobody has to know which there are.

The question becomes a run of its own, for the same person, with the asked agent's own tools and
rules, and the run that asked waits for its answer without keeping a worker busy. Only the assistant
has the tool for it, so questions cannot go round in circles. What the two runs share is in db.py
(RunQueue.ask) and services.py (make_private).

An answer that is all the person needs goes to them word for word, without another model call.
"""

import re
from typing import Any

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from langgraph.types import interrupt

from loop_server.custom import CustomAgent, CustomAgents
from loop_server.db import CannotAsk, Run, RunQueue, note_outside_text
from loop_server.given import files_with
from loop_server.guard import Access, current_run_id

ACCESS = {"ask_agent": Access.ALLOW}

# In what the tool returns, next to the text for the model.
PASSED_ON = "passed_on"

# The errors that are written for people. Others can hold internal details.
TOLD = (
    *("SpendCapReached", "DayLimitReached", "ModelSilent"),
    *("AgentRemoved", "NotTheirPlan", "PlanProblem", "PlanUsedUp", "RelayAway"),
)

# As slack.sender_line writes it. It has the timezone, which the agent may need.
SENDER = re.compile(r"From [^\n]*, timezone [^\n]*\):\n")

# What an agent that was asked is told, besides its job.
ASKED = """

An assistant asked you this for the person, who may get your answer exactly as you write it. So
write it for the person, in the language of the question, without mentioning the assistant. If
you could not answer or do all of it, begin with the words NOT ANSWERED, and then say what is
missing."""
NOT_ANSWERED = re.compile(r"\A[\s*_#]*NOT ANSWERED\b[*_:. ]*\s*")


async def whom_to_ask(agents: CustomAgents, person: str | None = None) -> str:
    """What the assistant is told with each message, or nothing.

    Only names, tools and skills. The instructions are what other people wrote, and could be meant
    to steer whoever reads them.
    """
    found = [agent for agent in await agents.all() if agent.is_shown_to(person)]
    paused = [agent.name for agent in found if agent.paused]
    found = [agent for agent in found if not agent.paused]
    lines = [f"- {agent.name} ({_has(agent)})" for agent in found if can_be_asked(agent)]
    text = "\n\nAgents you can ask, with their tools:\n" + "\n".join(lines) if lines else ""
    if alone := [f"- {a.name}, for {a.starts_by()}" for a in found if not can_be_asked(a)]:
        text += "\n\nAgents that work by themselves. You cannot ask them, but look_up_activity "
        text += "says what they did:\n" + "\n".join(alone)
    if paused:
        text += f"\n\nAgents that are paused, so nobody can use them: {', '.join(paused)}"
    return text


def _has(agent: CustomAgent) -> str:
    skills = f"; skills: {', '.join(agent.skills)}" if agent.skills else ""
    return (", ".join(agent.tools) or "no tools") + skills


def can_be_asked(agent: CustomAgent) -> bool:
    return not agent.reads_strangers and not agent.paused


def asking_tools(queue: RunQueue, agents: CustomAgents) -> list[BaseTool]:
    @tool
    async def ask_agent(
        name: str, question: str, runtime: ToolRuntime, pass_on: bool = False
    ) -> str | ToolMessage:
        """Ask one of the agents that people made, and get its answer.

        Args:
            name: The agent's name.
            question: All it needs to know, as it sees nothing of this conversation. Keep the
                person's own words where you can, and leave out what is private and not needed.
            pass_on: True if its answer will be all that the person needs. They then get it word
                for word, and you are done. False if you have to add to it, compare it or go on
                working with it. If it cannot answer, you get to see that either way.
        """
        run_id = current_run_id(runtime)
        # First, as the agent can have been changed or removed since it was asked.
        asked = await queue.asked(run_id, runtime.tool_call_id, name, question)
        if asked is None:
            agent = await agents.named(name)
            if agent is None or not can_be_asked(agent):
                if agent and agent.paused and not agent.reads_strangers:
                    return "This agent is paused. An admin or its owner can have you resume it."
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
        # With other calls at the same time, their results would be lost.
        alone = len(runtime.state["messages"][-1].tool_calls) == 1
        if pass_on and alone and _is_full(asked):
            return ToolMessage(
                "The person gets its answer word for word, as your next message.",
                name="ask_agent",
                tool_call_id=runtime.tool_call_id,
                artifact={PASSED_ON: asked.output},
            )
        async with queue.pool.connection() as conn:
            files = (await files_with(conn, [asked.id])).get(asked.id, [])
        if files:
            names = ", ".join(one.name for one in files)
            return f"{_answer(asked)}\n\n[The person gets these files with your answer: {names}]"
        return _answer(asked)

    return [ask_agent]


class PassOn(AgentMiddleware):
    """Makes the answer of an agent the assistant's own, in place of another model call.

    It is saved in the conversation like any other answer, so that people can refer to it.
    """

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state, runtime) -> dict[str, Any] | None:
        last = state["messages"][-1]
        if not isinstance(last, ToolMessage) or not isinstance(last.artifact, dict):
            return None
        answer = last.artifact.get(PASSED_ON)
        return {"messages": [AIMessage(answer)], "jump_to": "end"} if answer else None


def _is_full(asked: Run) -> bool:
    output = asked.output or ""
    return asked.status == "succeeded" and bool(output.strip()) and not NOT_ANSWERED.match(output)


def _answer(asked: Run) -> str:
    if asked.status == "succeeded":
        output = asked.output or ""
        if found := NOT_ANSWERED.match(output):
            return f"It could not answer all of it. {output[found.end() :]}".strip()
        return output or "It gave no answer."
    if asked.status == "stopped":
        return "It was stopped before it could answer."
    kind, _, text = (asked.error or "").partition(": ")
    return f"It could not answer. {text if kind in TOLD else 'Something went wrong.'}"
