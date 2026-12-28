"""Each provider's real client, against a local stand-in for its web API."""

import asyncio
import json
from decimal import Decimal

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from test_worker import finish, serving

from loop_server.agent import build_agent, current_time
from loop_server.config import KNOWN_PRICES, Price, Settings
from loop_server.guard import Access, cost_of
from loop_server.models import OPTIONS, make_model
from loop_server.worker import Worker

CLAUDE, GPT, GEMINI = (
    "anthropic:claude-opus-5-6",
    "openai:gpt-6.3-astra",
    "google_genai:gemini-4-carbon",
)
# Marks what only its own provider can read.
SECRETS = {CLAUDE: "claude-secret", GPT: "gpt-secret", GEMINI: "Z2VtaW5pLXNlY3JldA=="}


class FakeProviders:
    """Asks for the time once per message, then answers. Every call uses 1,000 input tokens,
    of which 100 were cached, and 100 output tokens."""

    def __init__(self):
        self.requests = []
        self.stalls = 0
        self.failures = 0
        self.drops = 0

    async def handle(self, request):
        body = await request.json()
        self.requests.append(body)
        if self.stalls:
            self.stalls -= 1
            await asyncio.sleep(3600)
        if self.drops:
            self.drops -= 1
            request.transport.close()
        if self.failures:
            self.failures -= 1
            status = 429 if self.failures else 503
            error = {"code": status, "message": "busy"}
            return web.json_response({"error": error}, status=status)
        if request.path.endswith("/messages"):
            return web.json_response(self.claude(body))
        if request.path.endswith("/responses"):
            return web.json_response(self.gpt(body))
        assert request.path.endswith("gemini-4-carbon:generateContent"), request.path
        return web.json_response(self.gemini(body))

    def claude(self, body):
        content = [{"type": "thinking", "thinking": "", "signature": SECRETS[CLAUDE]}]
        last = body["messages"][-1]["content"]
        done = isinstance(last, list) and last[-1]["type"] == "tool_result"
        if done:
            content.append({"type": "text", "text": "claude says noon"})
        else:
            call = {"type": "tool_use", "id": f"toolu_{len(self.requests)}"}
            content.append({**call, "name": "current_time", "input": {}})
        return {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "content": content,
            "stop_reason": "end_turn" if done else "tool_use",
            "usage": {"input_tokens": 900, "cache_read_input_tokens": 100, "output_tokens": 100},
        }

    def gpt(self, body):
        n = len(self.requests)
        output = [
            {
                "type": "reasoning",
                "id": f"rs_{n}",
                "summary": [],
                "encrypted_content": SECRETS[GPT],
            }
        ]
        if body["input"][-1].get("type") == "function_call_output":
            text = {"type": "output_text", "text": "gpt says noon", "annotations": []}
            answer = {"type": "message", "id": f"msg_{n}", "role": "assistant"}
            output.append({**answer, "status": "completed", "content": [text]})
        else:
            call = {"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}"}
            output.append(
                {**call, "name": "current_time", "arguments": "{}", "status": "completed"}
            )
        return {
            "id": f"resp_{n}",
            "object": "response",
            "created_at": 1,
            "status": "completed",
            "model": body["model"],
            "output": output,
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "service_tier": "default",
            "usage": {
                "input_tokens": 1000,
                "input_tokens_details": {"cached_tokens": 100, "cache_write_tokens": 0},
                "output_tokens": 100,
                "output_tokens_details": {"reasoning_tokens": 60},
                "total_tokens": 1100,
            },
        }

    def gemini(self, body):
        if any("functionResponse" in part for part in body["contents"][-1]["parts"]):
            part = {"text": "gemini says noon"}
        else:
            part = {"functionCall": {"name": "current_time", "args": {}}}
        part["thoughtSignature"] = SECRETS[GEMINI]
        return {
            "candidates": [
                {"content": {"role": "model", "parts": [part]}, "finishReason": "STOP", "index": 0}
            ],
            "modelVersion": "gemini-4-carbon",
            "usageMetadata": {
                "promptTokenCount": 1000,
                "cachedContentTokenCount": 100,
                "candidatesTokenCount": 40,
                "thoughtsTokenCount": 60,
                "totalTokenCount": 1100,
            },
        }


@pytest_asyncio.fixture
async def providers(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    fake = FakeProviders()
    app = web.Application(client_max_size=10_000_000)
    app.router.add_post("/{path:.*}", fake.handle)
    async with TestServer(app) as server:
        url = str(server.make_url("")).rstrip("/")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        monkeypatch.setenv("OPENAI_API_KEY", "k")
        monkeypatch.setenv("GOOGLE_API_KEY", "k")
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        monkeypatch.setenv("OPENAI_BASE_URL", url)
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", url)
        yield fake


async def ask(queue, database_url, model, message, thread_id=None, status="succeeded", attempts=1):
    settings = Settings(
        database_url=database_url, model=model, poll_seconds=0.05, max_attempts=attempts
    )
    agent = build_agent(
        make_model(settings),
        AsyncPostgresSaver(queue.pool),
        queue,
        [current_time],
        {"current_time": Access.ALLOW},
    )
    run = await queue.enqueue(message, thread_id)
    async with serving(Worker(queue, agent, settings)):
        [run] = await finish(queue, run)
    assert run.status == status, run.error
    return run


@pytest.mark.parametrize(
    ("model", "answer", "cost"),
    [
        # Two calls, each 900 new, 100 cached and 100 output tokens.
        (CLAUDE, "claude says noon", "0.01124"),
        (GPT, "gpt says noon", "0.02248"),
        (GEMINI, "gemini says noon", "0.01304"),
    ],
)
async def test_each_provider_uses_tools_and_is_metered(
    queue, database_url, providers, model, answer, cost
):
    run = await ask(queue, database_url, model, "What time is it?")
    assert run.output == answer
    assert (await queue.spent(run.id))[0] == Decimal(cost)
    # Its own reasoning goes back to it, which it needs in the middle of a tool call.
    assert SECRETS[model] in json.dumps(providers.requests[1])
    if model == GPT:
        first = providers.requests[0]
        assert (first["store"], first["service_tier"]) == (False, "default")


@pytest.mark.parametrize("first", [CLAUDE, GPT, GEMINI])
async def test_a_conversation_goes_on_after_the_model_changes(
    queue, database_url, providers, first
):
    run = await ask(queue, database_url, first, "What time is it?")
    for other in {CLAUDE, GPT, GEMINI} - {first}:
        providers.requests.clear()
        await ask(queue, database_url, other, "And now?", run.thread_id)
        sent = json.dumps(providers.requests[0])
        # It sees the earlier question, tool result and answer, but no one else's secrets.
        assert "What time is it?" in sent and "says noon" in sent
        assert sent.count("current_time") >= 2
        assert not [m for m, secret in SECRETS.items() if m != other and secret in sent]


@pytest.fixture
def impatient(monkeypatch):
    for options in OPTIONS.values():
        assert options["timeout"] == 300
        monkeypatch.setitem(options, "timeout", 0.5)
    monkeypatch.setattr("loop_server.worker.SILENT_PAUSE", 0)


@pytest.mark.parametrize("model", [CLAUDE, GPT, GEMINI])
async def test_a_silent_model_gets_one_more_try_after_the_run_gave_up_its_place(
    queue, database_url, providers, impatient, model
):
    providers.stalls = 1
    run = await ask(queue, database_url, model, "What time is it?", attempts=5)
    assert run.output.endswith("says noon")
    assert run.attempt == 2
    assert len(providers.requests) == 3  # The stalled call, its retry, and the answer.
    log = await queue.list_events(run.id)
    [event] = [e for e in log if e.kind == "model_call_failed"]
    assert event.detail["silent"] and 0.4 < event.detail["seconds"] < 5
    assert "retry_scheduled" in [e.kind for e in log]


@pytest.mark.parametrize("model", [CLAUDE, GPT, GEMINI])
async def test_a_model_that_stays_silent_ends_the_run_soon(
    queue, database_url, providers, impatient, model
):
    providers.stalls = 100
    run = await ask(queue, database_url, model, "Hi", status="failed", attempts=5)
    assert len(providers.requests) == 2
    assert run.error.startswith("ModelSilent: The model does not answer")


async def test_an_answer_in_between_ends_the_silence(queue):
    run = await queue.enqueue("x")
    for kind, silent in (("model_call_failed", True), ("model_call", None)):
        await queue.log(run.id, kind, silent=silent)
    await queue.log(run.id, "model_call_failed", silent=False)
    await queue.log(run.id, "model_call_failed", error="from before silence was noted")
    assert await queue.silent_calls(run.id) == 0
    await queue.log(run.id, "model_call_failed", silent=True)
    assert await queue.silent_calls(run.id) == 1


async def test_a_dropped_gemini_connection_is_tried_again(queue, database_url, providers):
    providers.drops = 1
    run = await ask(queue, database_url, GEMINI, "What time is it?")
    assert run.output == "gemini says noon" and run.attempt == 1
    assert "model_call_failed" in [event.kind for event in await queue.list_events(run.id)]


@pytest.mark.parametrize("model", [CLAUDE, GPT, GEMINI])
async def test_a_call_that_the_provider_fails_is_logged_and_tried_again(
    queue, database_url, providers, model
):
    providers.failures = 2
    run = await ask(queue, database_url, model, "What time is it?")
    assert run.output.endswith("says noon") and run.attempt == 1
    assert len(providers.requests) == 4
    kinds = [event.kind for event in await queue.list_events(run.id)]
    assert kinds.count("model_call_failed") == 2 and kinds.count("model_call") == 2


@pytest.mark.parametrize("model", [GPT, GEMINI])
def test_a_missing_key_is_named(database_url, monkeypatch, model):
    for name in ("OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "")
    with pytest.raises(ValueError, match="needs (OPENAI|GOOGLE)_API_KEY"):
        make_model(Settings(database_url=database_url, model=model))


def test_every_priced_model_can_be_made(database_url, providers):
    for name in KNOWN_PRICES:
        assert make_model(Settings(database_url=database_url, model=name))


def test_very_long_input_costs_more():
    price = Price(input=8, output=40, cache_read=0, cache_write=0, long_input_from=272_000)
    usage = {"input_tokens": 272_000, "output_tokens": 100_000}
    assert cost_of(usage, price) == Decimal("6.176")
    usage["input_tokens"] = 1_000_000
    assert cost_of(usage, price) == 22  # 16 + 6
