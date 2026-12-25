"""Every agent of the server, each with its own instructions and tools."""

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph

from loop_server import email, memory, pulls
from loop_server.agent import build_agent, make_tools
from loop_server.db import RunQueue


def build_agents(model: BaseChatModel, queue: RunQueue) -> dict[str, CompiledStateGraph]:
    saver = AsyncPostgresSaver(queue.pool)
    email_tools = email.email_tools(queue)
    agents = {
        "assistant": build_agent(model, saver, queue, make_tools(queue.pool)),
        email.AGENT: build_agent(
            model, saver, queue, email_tools, email.ACCESS, email.INSTRUCTIONS
        ),
        pulls.AGENT: build_agent(model, saver, queue, [], {}, pulls.INSTRUCTIONS),
    }
    for name, access, instructions in (
        (memory.LEARNER, memory.LEARN_ACCESS, memory.LEARN_INSTRUCTIONS),
        (memory.TIDIER, memory.TIDY_ACCESS, memory.TIDY_INSTRUCTIONS),
    ):
        tools = memory.note_tools(memory.Memory(queue.pool))
        tools = [tool for tool in tools if tool.name in access]
        agents[name] = build_agent(model, saver, queue, tools, access, instructions)
    return agents
