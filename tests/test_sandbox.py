import asyncio
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from scripted import ScriptedModel

from loop_server import sandbox
from loop_server.agents import CustomBuilder, build_agents
from loop_server.sandbox import SandboxError, run_code, safe_path
from loop_server.worker import Worker

INSIDE = Path(__file__).parent.parent / "sandbox" / "inside.py"


class FakeSandbox:
    """Answers like the real one, without running anything."""

    def __init__(self, folder: Path, name: str = "one") -> None:
        self.folder = str(folder)
        self.socket = folder / f"{name}.sock"
        self.requests: list[dict] = []
        self.answer: object = {"status": "finished", "output": "42\n"}

    async def serve(self, reader, writer) -> None:
        self.requests.append(json.loads(await reader.read()))
        raw = self.answer if isinstance(self.answer, bytes) else json.dumps(self.answer).encode()
        writer.write(raw)
        writer.close()


@pytest_asyncio.fixture
async def fake(tmp_path):
    fake = FakeSandbox(tmp_path)
    async with await asyncio.start_unix_server(fake.serve, fake.socket):
        yield fake


async def ask(queue, settings, model, folder, text="go", thread=None):
    """Send one message to the assistant. Returns its thread, tool results and files."""
    agents = build_agents(model, queue, sandbox_folder=folder)
    worker = Worker(queue, agents["assistant"], settings, agents)
    run = await queue.enqueue(text, thread or uuid4())
    await worker.process(await queue.claim(30, 5))
    run = await queue.get(run.id)
    assert run.status == "succeeded", run.error
    saver = AsyncPostgresSaver(queue.pool)
    config = {"configurable": {"thread_id": f"{run.thread_id}"}}
    state = await agents["assistant"].with_config(checkpointer=saver).aget_state(config)
    results = [m.text for m in state.values["messages"] if m.type == "tool"]
    return run.thread_id, results, state.values.get("files") or {}


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


async def test_the_agent_runs_code_on_its_files_and_keeps_what_it_makes(queue, settings, fake):
    made = {"out/sum.csv": b"sum\n42\n", "chart.png": b"\x89PNG\0\xff"}
    tricks = {"../../etc/passwd": b"x", "/abs": b"x", "skills/a/SKILL.md": b"x"}
    fake.answer = {
        "status": "finished",
        "output": "42\0\n",
        "files": {name: b64(data) for name, data in {**made, **tricks}.items()},
        "left_out": ["huge.bin"],
    }
    model = ScriptedModel(
        steps=["write_file", "write_file", "run_python"],
        args_of={
            "write_file": {"file_path": "/data/a.csv", "content": "x\n42\n"},
            "run_python": {"code": "print(42)"},
        },
    )
    _, results, files = await ask(queue, settings, model, fake.folder)
    assert "run_python" in model.offered
    [request] = fake.requests
    assert request["code"] == "print(42)"
    # Its own files, and nothing about loop.
    assert request.keys() == {"code", "language", "files", "skills"}
    assert (request["language"], request["skills"]) == ("python", {})
    assert {k: base64.b64decode(v) for k, v in request["files"].items()} == {
        "data/a.csv": b"x\n42\n"
    }
    assert results[-1].startswith("42\nSaved: /out/sum.csv, /chart.png\nPeople get none")
    for name in ("huge.bin", "etc/passwd", "/abs", "skills/a"):
        assert name in results[-1]
    assert set(files) == {"/data/a.csv", "/out/sum.csv", "/chart.png"}
    assert base64.b64decode(files["/chart.png"]["content"]) == made["chart.png"]


async def test_a_command_changes_and_removes_files_for_the_next_one(queue, settings, tmp_path):
    async with local_sandbox(tmp_path) as folder:
        model = ScriptedModel(
            steps=["write_file", "run_bash", "run_python", "read_file"],
            args_of={
                "write_file": {"file_path": "/old.txt", "content": "one\n"},
                "run_bash": {"command": "cat old.txt; mv old.txt new.txt; printf 'a\\0b' > odd"},
                "run_python": {
                    "code": "import os; print(sorted(os.listdir()), open('odd').read())"
                },
                "read_file": {"file_path": "/odd"},
            },
        )
        _, results, files = await ask(queue, settings, model, folder)
    assert "run_bash" in model.offered
    assert results[1] == (
        "one\nSaved: /new.txt, /odd\n"
        "People get none of these until you hand them over with give_files.\nRemoved: /old.txt"
    )
    assert results[2] == "['new.txt', 'odd'] ab"
    assert set(files) == {"/new.txt", "/odd"} and "a" in results[3]


async def test_a_conversation_does_not_get_the_files_of_another(queue, settings, fake):
    write = {"file_path": "/mine.csv", "content": "private"}
    model = ScriptedModel(steps=["write_file"], args=write)
    await ask(queue, settings, model, fake.folder)
    model = ScriptedModel(steps=["run_python"], args={"code": "1"})
    await ask(queue, settings, model, fake.folder)
    assert [request["files"] for request in fake.requests] == [{}]


async def test_what_is_too_large_stays_behind_and_is_named(queue, settings, fake, monkeypatch):
    monkeypatch.setattr(sandbox, "WORK_BYTES", 10)
    fake.answer = {"status": "finished", "files": {"b": b64(b"x" * 9), "c": b64(b"x")}}
    args = {"file_path": "/a", "content": "1234"}
    more = {"file_path": "/large", "content": "x" * 11}
    model = ScriptedModel(steps=["write_file", "run_python"], args=args, args_of={})
    model.args_of["run_python"] = {"code": "1"}
    thread, _, _ = await ask(queue, settings, model, fake.folder)
    model.args_of["write_file"] = more
    _, results, files = await ask(queue, settings, model, fake.folder, thread=thread)
    assert set(files) == {"/a", "/c", "/large"}
    assert "Not saved" in results[1] and "'b'" in results[1]
    assert fake.requests[1]["files"].keys() == {"a", "c"}
    assert "Not there for the code, as all is too large together: '/large'" in results[-1]


def test_skills_that_the_code_names_go_first(monkeypatch):
    monkeypatch.setattr(sandbox, "SKILL_BYTES", 10)
    files = {"one/SKILL.md": b"x" * 6, "two/SKILL.md": b"x" * 5, "two/a": b"x"}
    assert sandbox._fitting(files, "ls") == ({"one/SKILL.md": b"x" * 6}, ["two"])
    fitting, without = sandbox._fitting(files, "ls /skills/two")
    assert (fitting.keys(), without) == ({"two/SKILL.md", "two/a"}, ["one"])


async def test_without_the_sandbox_the_rest_goes_on(queue, settings, tmp_path):
    model = ScriptedModel(steps=["run_python"], args={"code": "1"})
    _, [result], _ = await ask(queue, settings, model, str(tmp_path / "missing"))
    assert result == sandbox.NOT_THERE
    # Not set up at all: the agent is not even told about it, and a call is blocked.
    model = ScriptedModel(steps=["run_python"], args={"code": "1"})
    _, [result], _ = await ask(queue, settings, model, "")
    assert "run_python" not in model.offered
    assert result != "42"


async def test_agents_that_read_strangers_text_cannot_run_code(queue, fake):
    model = ScriptedModel()
    agents = build_agents(model, queue, sandbox_folder=fake.folder)
    for name in agents.keys() - {"assistant"}:
        tools = agents[name].get_graph().nodes.get("tools")
        assert tools is None or "run_python" not in tools.data.tools_by_name, name
        assert tools is None or "run_bash" not in tools.data.tools_by_name, name
    assert "run_python" in agents["assistant"].get_graph().nodes["tools"].data.tools_by_name
    assert "run_python" in CustomBuilder(model, queue, None, fake.folder).tools


@pytest.mark.parametrize(
    "answer",
    [
        b"",
        b"not json",
        b"[" * 100_000,
        {"status": "hacked"},
        {"status": "finished", "output": "x" * 30_000},
        {"status": "finished", "files": {f"{i}": "" for i in range(101)}},
        {"status": "finished", "files": {"a": {"b": "c"}}},
        {"status": "finished", "files": {"a": "not base64"}},
        {"status": "finished", "gone": "a"},
        {"status": "busy"},
        b"x" * (sandbox.ANSWER_BYTES + 1),
    ],
)
async def test_answers_that_make_no_sense_are_refused(fake, answer, monkeypatch):
    monkeypatch.setattr(sandbox, "WAIT_SECONDS", 0)
    fake.answer = answer
    with pytest.raises(SandboxError):
        await run_code(fake.folder, "1")


async def test_a_busy_sandbox_is_passed_over_for_a_free_one(fake, tmp_path):
    fake.answer = {"status": "busy"}
    free = FakeSandbox(tmp_path, "two")
    async with await asyncio.start_unix_server(free.serve, free.socket):
        for _ in range(8):
            assert (await run_code(fake.folder, "1")).output == "42\n"
    assert len(free.requests) == 8


async def test_code_waits_until_a_sandbox_is_free(fake):
    fake.answer = {"status": "busy"}
    waiting = asyncio.create_task(run_code(fake.folder, "1"))
    await asyncio.sleep(0.5)
    fake.answer = {"status": "finished", "output": "at last"}
    assert (await waiting).output == "at last"


async def test_sockets_of_sandboxes_that_are_gone_are_passed_over(fake, tmp_path):
    with socket.socket(socket.AF_UNIX) as old:
        old.bind(str(tmp_path / "gone.sock"))
    for _ in range(8):
        assert (await run_code(fake.folder, "1")).output == "42\n"
    fake.socket.unlink()
    with pytest.raises(SandboxError, match="not running"):
        await run_code(fake.folder, "1")


async def test_too_much_is_not_sent(fake):
    with pytest.raises(SandboxError, match="too large"):
        await run_code(fake.folder, "1", {"a": b"x" * sandbox.SENT_BYTES})
    assert not fake.requests


def test_names_of_files_that_come_back():
    assert safe_path("a b/ü.csv") == "/a b/ü.csv"
    for name in ["", ".", "/etc/passwd", "../a", "a/../../b", "a\nb", "a\0b", "a\\b", "x" * 201]:
        assert safe_path(name) is None, name


def run_inside(
    tmp_path, code: str, files: dict[str, bytes] | None = None, seconds=10, **more
) -> dict:
    sent = {name: b64(data) for name, data in (files or {}).items()}
    return run_request(tmp_path, {"code": code, "files": sent, **more}, seconds)


def run_request(tmp_path, request: dict, seconds=10) -> dict:
    work, scratch, skills = tmp_path / "work", tmp_path / "scratch", tmp_path / "skills-there"
    for folder in (work, scratch, skills):
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
    places = {
        "SANDBOX_WORK": str(work),
        "SANDBOX_SCRATCH": str(scratch),
        "SANDBOX_SKILLS": str(skills),
        "SANDBOX_SECONDS": str(seconds),
    }
    done = subprocess.run(
        [sys.executable, INSIDE],
        input=json.dumps(request).encode(),
        capture_output=True,
        env={"PATH": os.environ["PATH"], **places},
        check=True,
    )
    return json.loads(done.stdout)


@asynccontextmanager
async def local_sandbox(tmp_path):
    """Runs the code for real, but on this computer. Only for the code of tests."""

    async def serve(reader, writer):
        request = json.loads(await reader.read())
        writer.write(json.dumps(await asyncio.to_thread(run_request, tmp_path, request)).encode())
        writer.close()

    folder = tmp_path / "sockets"
    folder.mkdir()
    async with await asyncio.start_unix_server(serve, folder / "one.sock"):
        yield str(folder)


def test_inside_runs_scripts_of_skills_and_leaves_them_out(tmp_path):
    script = b'#!/bin/bash\necho "$1" > made.txt; echo x > "$SANDBOX_SKILLS/new"\n'
    code = 'rm a; "$SANDBOX_SKILLS/up/scripts/go.sh" hello; exit 3'
    skills = {"up/scripts/go.sh": b64(script)}
    result = run_inside(tmp_path, code, {"a": b"1", "b": b""}, language="bash", skills=skills)
    assert result == {
        "status": "failed",
        "output": "",
        "files": {"made.txt": b64(b"hello\n")},
        "left_out": [],
        "gone": ["a"],
    }


def test_inside_returns_only_new_and_changed_files(tmp_path):
    code = """
import os
print(open("in/a").read())
open("in/b", "w").write("changed")
open("new", "w").write("new")
open("picture", "wb").write(b"\\xff\\xfe")
open("big", "w").write("x" * 10_000_001)
open("empty", "w")
os.symlink("/etc/passwd", "link")
os.mkfifo("pipe")
"""
    result = run_inside(tmp_path, code, {"in/a": b"hello", "in/b": b"before"})
    assert result == {
        "status": "finished",
        "output": "hello\n",
        "files": {
            "empty": "",
            "in/b": b64(b"changed"),
            "new": b64(b"new"),
            "picture": b64(b"\xff\xfe"),
        },
        "left_out": ["big"],
        "gone": [],
    }


def test_inside_shows_errors_and_shortens_output(tmp_path):
    result = run_inside(tmp_path, "print('a' * 50_000)\nraise ValueError('the end')")
    assert result["status"] == "failed"
    assert result["output"].startswith("aaa")
    assert result["output"].endswith("ValueError: the end\n")
    assert "bytes left out" in result["output"] and len(result["output"]) < 25_000


def test_inside_stops_slow_code_and_keeps_what_it_printed(tmp_path):
    code = "import time\nprint('so far', flush=True)\ntime.sleep(60)"
    result = run_inside(tmp_path, code, seconds=1)
    assert (result["status"], result["output"]) == ("too_slow", "so far\n")
