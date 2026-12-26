"""A stand-in model that follows a script, and the worker process the crash test kills."""

import asyncio
import os
import sys
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from loop_server.agent import build_agent
from loop_server.config import Price, Settings
from loop_server.db import RunQueue, open_pool
from loop_server.guard import Access
from loop_server.worker import Worker

# One dollar per call, as each reply below reports a million output tokens.
PRICE = Price(input=0, output=1, cache_read=0, cache_write=0)
SCRIPTED = {
    "model": "scripted",
    "prices": {"scripted": PRICE},
    "max_run_usd": 50,
    "max_person_day_usd": 50,
    "max_outside_day_usd": 50,
    "conversation_tokens": 5_000_000,
}


class ScriptedModel(BaseChatModel):
    """Calls each tool in `steps` once per user message, then answers."""

    # A list inside the list means calls made at the same time.
    steps: list[str | list[str]] = []
    args: dict = {}
    offered: list[str] = []
    # Arguments for one tool, where "args" does not fit.
    args_of: dict[str, dict] = {}

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        self.offered[:] = [tool.name for tool in tools]
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        humans = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
        done = sum(isinstance(m, AIMessage) for m in messages[humans[-1] :])
        usage = {"input_tokens": 0, "output_tokens": 1_000_000, "total_tokens": 1_000_000}
        if done < len(self.steps):
            step = self.steps[done]
            calls = [
                {
                    "name": name,
                    "args": self.args_of.get(name, self.args),
                    "id": f"call-{len(messages)}-{i}",
                }
                for i, name in enumerate([step] if isinstance(step, str) else step)
            ]
            reply = AIMessage("", tool_calls=calls, usage_metadata=usage)
        else:
            text = f"answer {len(humans)}: {messages[humans[-1]].text}"
            reply = AIMessage(text, usage_metadata=usage)
        return ChatResult(generations=[ChatGeneration(message=reply)])


async def main(log_file: Path, hang: bool, ask: bool) -> None:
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
        database_url=os.environ["LOOP_DATABASE_URL"], lease_seconds=2, poll_seconds=0.1, **SCRIPTED
    )
    async with open_pool(settings.database_url) as pool:
        queue = RunQueue(pool)
        agent = build_agent(
            ScriptedModel(steps=["first", "second"]),
            AsyncPostgresSaver(pool),
            queue,
            [first, second],
            {"first": Access.ALLOW, "second": Access.ASK if ask else Access.ALLOW},
        )
        await Worker(queue, agent, settings).serve(asyncio.Event())


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), "hang" in sys.argv, "ask" in sys.argv))
