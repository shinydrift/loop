"""Guardrails that hold whatever the model says: tool access, approvals and spend caps."""

import re
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

import aiohttp
from langchain.agents.middleware import AgentMiddleware, ModelRetryMiddleware
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelRateLimitError,
    ModelTimeoutError,
)
from langchain_core.messages import ToolMessage
from langchain_core.outputs import LLMResult
from langgraph.errors import GraphBubbleUp
from langgraph.prebuilt import ToolRuntime
from langgraph.types import interrupt

from loop_server.config import Price, Settings
from loop_server.db import Action, RunQueue, clean

# Saved with each checkpoint, to tell which run it came from.
RUN_KEY = "loop_run_id"
# Saved the same way, for a run that writes a handover. It gets no tools.
PURPOSE_KEY = "loop_purpose"
HANDOVER = "handover"

LOGGED_CHARACTERS = 2_000


def current_run_id(runtime: ToolRuntime) -> UUID:
    return UUID(runtime.config["metadata"][RUN_KEY])


class Access(Enum):
    # Runs at once, and may run again after a crash. Only for tools that are safe to repeat
    # and change nothing outside this server.
    ALLOW = "allow"
    # Waits for a person's yes, then runs at most once.
    ASK = "ask"
    # Like ALLOW, until the conversation holds text that others wrote. From then on like ASK, as
    # that text could have talked the agent into the call.
    CAREFUL = "careful"


# Says why a call should not even be put to a person, or None.
Refusal = Callable[[UUID, str, dict[str, Any]], Awaitable[str | None]]
# Finds out what a call would do, for the person who is asked, or raises NotPossible. None if the
# arguments say it all.
Preview = Callable[[UUID, str, dict[str, Any]], Awaitable[dict[str, Any] | None]]


def connection_of(tool: str) -> str | None:
    """The connection that a tool belongs to, if it does. See connections.py."""
    found = re.match(r"([a-z][a-z0-9]{1,19})__", tool)
    return found[1] if found else None


def source_of(tool: str) -> str | None:
    """Where the text comes from that a tool returns, if it is from another system."""
    if tool.startswith("loom_"):
        return "loom"
    if tool in ("search_documents", "read_document"):
        return "documents"
    return connection_of(tool)


class NotPossible(Exception):
    """The call would fail, so nobody should be asked. The message is meant for the agent."""


class ToolGuard(AgentMiddleware):
    """Blocks every tool that is not listed, and holds the ones that need approval."""

    def __init__(
        self,
        queue: RunQueue,
        access: Mapping[str, Access],
        refusal: Refusal | None = None,
        preview: Preview | None = None,
    ) -> None:
        super().__init__()
        self.queue = queue
        self.access = access
        self.refusal = refusal
        self.preview = preview

    async def awrap_model_call(self, request, handler):
        # Hiding a tool only saves the model a wasted call. awrap_tool_call does the blocking.
        listed = [
            tool
            for tool in request.tools
            if (tool.get("name") if isinstance(tool, dict) else tool.name) in self.access
        ]
        return await handler(request.override(tools=listed))

    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        run_id = current_run_id(request.runtime)
        access = self.access.get(call["name"])
        if request.runtime.config["metadata"].get(PURPOSE_KEY) == HANDOVER:
            return _reply(call, "No tools now. Answer with the handover.", error=True)
        if access is None:
            await self.queue.log(run_id, "tool_blocked", tool=call["name"])
            return _reply(call, "This tool is not allowed.", error=True)
        if access is Access.ASK:
            return await self._ask(run_id, request, handler, self.refusal, self.preview)
        own = source_of(call["name"])
        if access is Access.CAREFUL and await self.queue.has_outside_text(run_id, besides=own):
            return await self._ask(run_id, request, handler)
        return await self._run(run_id, request, handler)

    async def _ask(
        self,
        run_id: UUID,
        request,
        handler,
        refusal: Refusal | None = None,
        preview: Preview | None = None,
    ) -> ToolMessage:
        call, shown = request.tool_call, None
        # Not for one that was asked already: its answer stands.
        if not await self.queue.was_proposed(run_id, call["id"]):
            reason = refusal and await refusal(run_id, call["name"], call["args"])
            if not reason and not await self.queue.can_ask(run_id):
                reason = "This needs a person's yes, and nobody is here to give it."
            if not reason and preview:
                try:
                    shown = await preview(run_id, call["name"], call["args"])
                except NotPossible as error:
                    reason = str(error)
            if reason:
                await self.queue.log(run_id, "tool_refused", tool=call["name"], reason=reason)
                return _reply(call, f"Not done: {reason}", error=True)
        action = await self.queue.propose_action(
            run_id, call["id"], call["name"], call["args"], shown
        )
        if (action.tool, action.args) != (call["name"], call["args"]):
            return _reply(call, "Not done: this call reused the id of another one.", error=True)
        if action.status == "pending":
            # Ends this attempt. The run comes back here once the decision is recorded.
            interrupt({"action_id": str(action.id)})
        if action.status == "rejected":
            reason = f" They said: {action.note}" if action.note else ""
            return _reply(call, f"Not done: the person declined this.{reason}", error=True)
        if action.status == "expired":
            text = "Not done: nobody answered in time. Do not ask again now, but say so."
            return _reply(call, text, error=True)
        if action.status in ("done", "failed"):
            return _reply(call, action.result, error=action.status == "failed")
        if action.status == "approved" and await self.queue.begin_action(action):
            return await self._run_once(run_id, action, request, handler)
        if action.status == "executing":
            return _reply(
                call,
                "Outcome unknown: the server was interrupted while doing this, so it may or may "
                "not have happened. Check before you try again.",
                error=True,
            )
        return _reply(call, "Not done: the run was stopped.", error=True)

    async def _run_once(self, run_id: UUID, action: Action, request, handler) -> ToolMessage:
        try:
            reply = await self._run(run_id, request, handler)
        except Exception as error:
            # Raising would retry the run. The person approved one try, so report it instead.
            text = f"{type(error).__name__}: {error}. It may have partly happened."
            reply = _reply(request.tool_call, text, error=True)
        status = "failed" if reply.status == "error" else "done"
        await self.queue.finish_action(action, status, reply.text)
        return reply

    async def _run(self, run_id: UUID, request, handler):
        call = request.tool_call
        which = {"tool": call["name"], "call": call["id"]}
        await self.queue.log(run_id, "tool_started", args=_short(call["args"]), **which)
        try:
            reply = await handler(request)
        except GraphBubbleUp:
            raise  # Not a failure. The tool waits for something, and will be called again.
        except Exception as error:
            await self.queue.log(run_id, "tool_failed", error=_short(error), **which)
            raise
        result = reply.text if isinstance(reply, ToolMessage) else ""
        failed = isinstance(reply, ToolMessage) and reply.status == "error"
        await self.queue.log(
            run_id,
            "tool_failed" if failed else "tool_finished",
            result=_short(result),
            **which,
        )
        return reply


def _reply(call: Mapping[str, Any], text: str | None, error: bool) -> ToolMessage:
    return ToolMessage(
        text or "",
        name=call["name"],
        tool_call_id=call["id"],
        status="error" if error else "success",
    )


def _short(value: object) -> str:
    text = str(value)
    return text if len(text) <= LOGGED_CHARACTERS else text[:LOGGED_CHARACTERS] + "…"


# When the same model call could work a little later. The last two come from Google's client.
PASSING = (
    ModelRateLimitError,
    ModelAPIError,
    ModelConnectionError,
    ModelTimeoutError,
    TimeoutError,
    aiohttp.ClientError,
)


# When the model said nothing at all for as long as we wait. See OPTIONS in models.py.
SILENCE = (ModelTimeoutError, TimeoutError)


def _worth_another_try(error: Exception) -> bool:
    # Not after silence, as each try could take minutes. The run gives up its place first.
    return isinstance(error, PASSING) and not isinstance(error, SILENCE)


def model_retries() -> ModelRetryMiddleware:
    """Tries a failed model call again. SpendMeter logs each failure."""
    return ModelRetryMiddleware(max_retries=3, retry_on=_worth_another_try, on_failure="error")


class ModelSilent(Exception):
    """The model did not answer, again and again. The message is for people."""


class SpendCapReached(Exception):
    pass


class DayLimitReached(SpendCapReached):
    """Not this run is too expensive, but the day. It can go on once the day is over."""

    def __init__(self, text: str, until: datetime) -> None:
        super().__init__(text)
        self.until = until


class NotTheirPlan(Exception):
    """The model runs on one person's own Claude plan, and this run is not theirs."""


class SpendMeter(AsyncCallbackHandler):
    """Records what each model call costs or why it failed, and refuses new calls at a cap.

    It also keeps everyone else off a model that runs on one person's own plan.

    It listens to the model itself, so it also counts calls the harness makes on its own,
    such as summaries.
    """

    # Without this, LangChain would log an error raised here and make the call anyway.
    raise_error = True

    def __init__(self, queue: RunQueue, settings: Settings, price: Price, run_id: UUID) -> None:
        self.queue = queue
        self.settings = settings
        self.price = price
        self.loop_run_id = run_id
        self.began: dict[UUID, float] = {}
        # Whether the last call ended because the model did not answer.
        self.silent = False
        # For a run that may spend less than others.
        self.most: Decimal | None = None

    def use(self, settings: Settings) -> None:
        """Another model than the server's usual one, before the first call."""
        self.settings, self.price = settings, settings.price()

    async def on_chat_model_start(self, serialized, messages, *, run_id: UUID, **kwargs) -> None:
        if self.settings.uses_plan:
            person = await self.queue.works_for(self.loop_run_id)
            if person != self.settings.claude_person and not self.queue.is_all_theirs:
                raise NotTheirPlan(
                    "loop runs on one person's own Claude plan, which may not do work for anyone "
                    "else."
                )
        self.began[run_id] = time.monotonic()
        self.silent = False
        run, day, ends = await self.queue.spent(self.loop_run_id)
        # Read each time, as an admin can change them at any moment.
        limits = self.settings.model_copy(update=await self.queue.limits())
        most = min(limits.max_run_usd, self.most or limits.max_run_usd)
        if run >= most:
            raise SpendCapReached(f"This run has spent ${run:.2f} of its ${most} limit.")
        if day >= limits.max_day_usd:
            raise DayLimitReached(
                f"Today's runs have spent ${day:.2f} of the ${limits.max_day_usd} daily "
                "limit, which resets at midnight UTC.",
                ends,
            )

        share, spent = await self.queue.spent_share(self.loop_run_id)
        outside = share == "outside"
        limit = limits.max_outside_day_usd if outside else limits.max_person_day_usd
        if share and spent >= limit:
            whose = "Emails and new pull requests have" if outside else f"{share} has"
            raise DayLimitReached(
                f"{whose} spent ${spent:.2f} of a ${limit} share of the daily limit, which resets "
                "at midnight UTC.",
                ends,
            )

    async def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs) -> None:
        seconds = self._seconds(run_id)
        # A run that is stopped ends its call too, which is no failure.
        if isinstance(error, Exception) and not isinstance(error, SpendCapReached | NotTheirPlan):
            text = _short(f"{type(error).__name__}: {error}")
            self.silent = isinstance(error, SILENCE)
            await self.queue.log(
                self.loop_run_id,
                "model_call_failed",
                error=clean(text),
                seconds=seconds,
                silent=self.silent,
            )

    def _seconds(self, run_id: UUID) -> float | None:
        began = self.began.pop(run_id, None)
        return None if began is None else round(time.monotonic() - began, 1)

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs) -> None:
        seconds = self._seconds(run_id)
        for generations in response.generations:
            usage = getattr(generations[0].message, "usage_metadata", None)
            if not usage:
                raise SpendCapReached("The model did not report its usage, so it cannot be capped.")
            await self.queue.log(
                self.loop_run_id,
                "model_call",
                cost_of(usage, self.price),
                model=self.settings.model,
                input_tokens=usage["input_tokens"],
                cached_tokens=(usage.get("input_token_details") or {}).get("cache_read") or 0,
                output_tokens=usage["output_tokens"],
                seconds=seconds,
            )


def cost_of(usage: Mapping[str, Any], price: Price) -> Decimal:
    details = usage.get("input_token_details") or {}
    read = details.get("cache_read") or 0
    # Anthropic charges twice the input price to cache for an hour.
    hour_write = details.get("ephemeral_1h_input_tokens") or 0
    write = (details.get("cache_creation") or 0) + (details.get("ephemeral_5m_input_tokens") or 0)
    fresh = usage["input_tokens"] - read - write - hour_write
    input_cost = (
        fresh * price.input
        + read * price.cache_read
        + write * price.cache_write
        + hour_write * price.input * 2
    )
    output_cost = usage["output_tokens"] * price.output
    if price.long_input_from and usage["input_tokens"] > price.long_input_from:
        input_cost *= 2
        output_cost *= Decimal("1.5")
    return (input_cost + output_cost) / 1_000_000
