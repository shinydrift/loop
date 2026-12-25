"""Settings that change while the server runs. The parts here are real processes."""

import asyncio
import os
import signal
import sys
from contextlib import asynccontextmanager

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer, unused_port
from test_crash import until

from loop_server import check
from loop_server.supervise import read

GOOD, OTHER = "a-good-key-123456", "another-key-123456"


@pytest.fixture
def server(tmp_path, database_url):
    """Runs "loop-server api" on a settings file in a folder of its own."""
    path = tmp_path / ".env"
    port = unused_port()

    class Server:
        output = ""

        def save(self, text):
            # The way many editors save: a new file takes the old one's place.
            new = tmp_path / "new"
            new.write_text(text)
            new.replace(path)

        async def accepts(self, key):
            url = f"http://127.0.0.1:{port}/threads/{'0' * 8}-0000-0000-0000-{'0' * 12}/runs"
            try:
                async with (
                    aiohttp.ClientSession() as session,
                    session.get(url, headers={"Authorization": f"Bearer {key}"}) as response,
                ):
                    return response.status == 200
            except aiohttp.ClientError:
                return False

        async def logged(self, text):
            async def found():
                return text in self.output

            await until(found, 30)

        @asynccontextmanager
        async def running(self):
            env = {k: v for k, v in os.environ.items() if not k.startswith("LOOP_")}
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "loop_server.supervise",
                "api",
                "--port",
                str(port),
                cwd=tmp_path,
                env={**env, "LOOP_CONFIG_FILE": str(path), "LOOP_DATABASE_URL": database_url},
                stderr=asyncio.subprocess.PIPE,
            )

            async def collect():
                async for line in process.stderr:
                    self.output += line.decode()

            collecting = asyncio.create_task(collect())
            try:
                yield process
            finally:
                if process.returncode is None:
                    process.send_signal(signal.SIGTERM)
                await asyncio.wait_for(process.wait(), 20)
                await collecting

    return Server()


async def test_a_good_edit_is_used_and_a_broken_one_is_not(queue, server):
    server.save(f"LOOP_API_KEY={GOOD}\n")
    async with server.running() as process:
        await until(lambda: server.accepts(GOOD), 30)
        server.save(f"# Only a comment\nLOOP_API_KEY={OTHER}\n")
        await until(lambda: server.accepts(OTHER), 30)
        assert not await server.accepts(GOOD)

        server.save("LOOP_API_KEY=tooshort\n")
        await server.logged("still running with the earlier ones")
        assert await server.accepts(OTHER)
        assert "LOOP_API_KEY: " in server.output
        assert "tooshort" not in server.output

        server.save(f"LOOP_API_KEY={GOOD}\n")
        await until(lambda: server.accepts(GOOD), 30)
    assert process.returncode == 0
    assert not await server.accepts(GOOD)


async def test_starting_with_a_broken_file_waits_for_a_fix(queue, server):
    async with server.running():
        await server.logged("waiting for a fix")
        server.save(f"LOOP_API_KEY={GOOD}\n")
        await until(lambda: server.accepts(GOOD), 30)


def test_reading_the_file(tmp_path):
    path = tmp_path / ".env"
    assert read(path) == {}
    path.write_text("A=1\n# B=2\nC='x y' # why\nD=\nE=a${A}$b\nF\n")
    assert read(path) == {"A": "1", "C": "x y", "D": "", "E": "a${A}$b"}


@pytest.mark.parametrize(
    ("model", "key", "variable"),
    [
        ("anthropic:claude-opus-5-6", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"),
        ("openai:gpt-6.2-sol", "OPENAI_API_KEY", "OPENAI_BASE_URL"),
        ("google_genai:gemini-4-hydrogen", "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL"),
    ],
)
async def test_a_wrong_model_key_is_found(monkeypatch, database_url, model, key, variable):
    status = 200

    async def answer(request):
        assert request.path.endswith("/models/" + model.partition(":")[2])
        assert any("secret-key" in value for value in request.headers.values())
        return web.json_response({}, status=status)

    app = web.Application()
    app.router.add_get("/{path:.*}", answer)
    async with TestServer(app) as running:
        monkeypatch.setenv("LOOP_DATABASE_URL", database_url)
        monkeypatch.setenv("LOOP_MODEL", model)
        monkeypatch.setenv(key, "secret-key")
        monkeypatch.setenv(variable, str(running.make_url("")))
        assert await check.problem_with("worker") is None
        status = 401
        problem = await check.problem_with("worker")
        assert "refused the key" in problem and "secret-key" not in problem
        status = 503  # Their trouble, not ours.
        assert await check.problem_with("worker") is None
    assert await check.problem_with("worker") is None  # Offline.
    monkeypatch.setenv(key, "")
    assert f"needs {key}" in await check.problem_with("worker")


async def test_a_model_without_a_price_is_found(monkeypatch, database_url):
    monkeypatch.setenv("LOOP_DATABASE_URL", database_url)
    monkeypatch.setenv("LOOP_MODEL", "openai:nothing")
    assert "No price" in await check.problem_with("worker")
