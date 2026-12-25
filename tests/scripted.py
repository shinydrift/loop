"""A stand-in model that follows a script, and the worker process the crash test kills."""

import asyncio
import os
import sys
from pathlib import Path

from deepagents import create_deep_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from loop_server.config import Settings
from loop_server.db import RunQueue, open_pool
from loop_server.worker import Worker


class ScriptedModel(BaseChatModel):
    """Calls each tool in `steps` once per user message, then answers."""

    steps: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        humans = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
        done = sum(isinstance(m, ToolMessage) for m in messages[humans[-1] :])
        if done < len(self.steps):
            call = {"name": self.steps[done], "args": {}, "id": f"call-{len(messages)}"}
            reply = AIMessage("", tool_calls=[call])
        else:
            reply = AIMessage(f"answer {len(humans)}: {messages[humans[-1]].text}")
        return ChatResult(generations=[ChatGeneration(message=reply)])


async def main(log_file: Path, hang: bool) -> None:
    def record(line: str) -> None:
        with log_file.open("a") as f:
            f.write(line + "\n")

    @tool
    async def first() -> str:
        """First step."""
        record("first")
        return "ok"

    @tool
    async def second() -> str:
        """Second step."""
        record("second")
        if hang:
            await asyncio.sleep(600)
        return "ok"

    settings = Settings(
        database_url=os.environ["LOOP_DATABASE_URL"], lease_seconds=2, poll_seconds=0.1
    )
    async with open_pool(settings.database_url) as pool:
        agent = create_deep_agent(
            model=ScriptedModel(steps=["first", "second"]),
            tools=[first, second],
            checkpointer=AsyncPostgresSaver(pool),
        )
        await Worker(RunQueue(pool), agent, settings).serve(asyncio.Event())


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2] == "hang"))
