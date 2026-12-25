"""Every agent of the server, each with its own instructions and tools."""

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph

from loop_server import custom, email, memory, pulls
from loop_server.agent import FILE_ACCESS, build_agent, make_tools
from loop_server.custom import CustomAgents
from loop_server.db import RunQueue
from loop_server.guard import Access


def build_agents(model: BaseChatModel, queue: RunQueue) -> dict[str, CompiledStateGraph]:
    saver = AsyncPostgresSaver(queue.pool)
    email_tools = email.email_tools(queue)
    agents = {
        "assistant": build_agent(
            model,
            saver,
            queue,
            make_tools(queue.pool),
            refusal=CustomAgents(queue.pool).refusal,
        ),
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


class CustomBuilder:
    """Builds the agents that people made, from what the database says about them."""

    def __init__(self, model: BaseChatModel, queue: RunQueue) -> None:
        self.model = model
        self.queue = queue
        self.agents = CustomAgents(queue.pool)
        self.tools = {tool.name: tool for tool in make_tools(queue.pool)}

    async def build(self, key: str) -> CompiledStateGraph:
        agent = await self.agents.of_run(key)
        # Only from the list for custom agents, whatever the database says.
        names = [name for name in agent.tools if name in custom.TOOLS]
        return build_agent(
            self.model,
            AsyncPostgresSaver(self.queue.pool),
            self.queue,
            [self.tools[name] for name in names],
            {**FILE_ACCESS, **dict.fromkeys(names, Access.ALLOW)},
            custom.INSTRUCTIONS.format(name=agent.name, job=agent.instructions),
        )
