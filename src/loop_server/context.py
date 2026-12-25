"""What the model is sent of a conversation, arranged so that providers can reuse their cache.

A provider charges little for the beginning of a call that is the same as in an earlier call. So
what was sent once stays the same, and what is only for one run comes last:

    instructions and tools | earlier runs | this message | notes | this run's own steps

Only the notes, and the model's private reasoning, are missing when the next run sends this one
again. The notes belong to one person, and others may go on with the conversation. The reasoning is
left out because Claude refuses it once the notes before it are gone.
"""

import re
from typing import Any
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langgraph.config import get_config
from psycopg_pool import AsyncConnectionPool

from loop_server.guard import RUN_KEY

# For Claude, which caches up to marked places, at most four. The last is the end of the call.
MARK = {"cache_control": {"type": "ephemeral"}}
OPENAI_MARK = {"prompt_cache_breakpoint": {"mode": "explicit"}}
REASONING = ("thinking", "redacted_thinking")


class Context(AgentMiddleware):
    """Adds the notes to a call, and marks what can be cached. Nothing here is saved."""

    # Takes the place of the one that Deep Agents adds. That one marks only the end, which has
    # the notes before it, so the next run would find nothing in the cache.
    name = "AnthropicPromptCachingMiddleware"

    def __init__(self, pool: AsyncConnectionPool) -> None:
        super().__init__()
        self.pool = pool

    async def awrap_model_call(self, request, handler):
        run_id = get_config()["metadata"][RUN_KEY]
        async with self.pool.connection() as conn:
            cur = await conn.execute("select notes from runs where id = %s", (UUID(run_id),))
            row = await cur.fetchone()
        messages = arrange(request.messages, run_id, row["notes"] if row else None, request.model)
        if provider(request.model) != "anthropic":
            return await handler(request.override(messages=messages))
        system = request.system_message
        return await handler(
            request.override(
                messages=messages,
                # The tools come before it, so this covers them too.
                system_message=system and SystemMessage(_marked(_blocks(system.content), MARK)),
                model_settings={**request.model_settings, **MARK},
            )
        )


def provider(model: BaseChatModel) -> str:
    return model._llm_type.partition("-")[0]


def mark_for(model: BaseChatModel) -> dict[str, Any] | None:
    kind = provider(model)
    if kind == "anthropic":
        return MARK
    # OpenAI's models before GPT-5.6 know no marks. Google finds the beginning by itself.
    version = re.match(r"gpt-(\d+)(?:\.(\d+))?", getattr(model, "model_name", "") or "")
    if kind == "openai" and version and (int(version[1]), int(version[2] or 0)) >= (5, 6):
        return OPENAI_MARK
    return None


def arrange(
    messages: list[AnyMessage], run_id: str, notes: str | None, model: BaseChatModel
) -> list[AnyMessage]:
    now = next((i for i, message in enumerate(messages) if message.id == run_id), None)
    if now is None:
        # Deep Agents put a summary in place of the beginning, as this run became very long.
        now = next((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), 0)
    if not messages:
        return messages
    earlier, current = list(messages[:now]), list(messages[now:])
    if provider(model) == "anthropic":
        earlier = [kept for message in earlier if (kept := _without_reasoning(message))]
    if mark := mark_for(model):
        # Where the last run left a mark, and where the next one will look for it.
        last = next((i for i in reversed(range(now)) if _is_from_person(earlier, i)), None)
        if last is not None:
            earlier[last] = _with(earlier[last], _marked(_blocks(earlier[last].content), mark))
        current[0] = _with(current[0], _marked(_blocks(current[0].content), mark))
    if notes and isinstance(current[0], HumanMessage):
        blocks = [*_blocks(current[0].content), {"type": "text", "text": notes}]
        current[0] = _with(current[0], blocks)
    return [*earlier, *current]


def _is_from_person(messages: list[AnyMessage], index: int) -> bool:
    return index < len(messages) and isinstance(messages[index], HumanMessage)


def _with(message: AnyMessage, content: Any) -> AnyMessage:
    return message.model_copy(update={"content": content})


def _blocks(content: str | list[Any]) -> list[Any]:
    parts = [content] if isinstance(content, str) else content
    return [{"type": "text", "text": part} if isinstance(part, str) else part for part in parts]


def _marked(blocks: list[Any], mark: dict[str, Any]) -> list[Any]:
    return [*blocks[:-1], {**blocks[-1], **mark}] if blocks else blocks


def _without_reasoning(message: AnyMessage) -> AnyMessage | None:
    if not isinstance(message, AIMessage) or isinstance(message.content, str):
        return message
    kept = [
        block
        for block in message.content
        if not (isinstance(block, dict) and block.get("type") in REASONING)
    ]
    if len(kept) == len(message.content):
        return message
    # An answer without any content is refused.
    return _with(message, kept) if kept or message.tool_calls else None
