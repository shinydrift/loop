"""Runs code that the agent writes, in the separate sandbox part. See sandbox/server.py.

The code gets the files of the agent's own conversation and those of its skills. It has no network,
but can install packages from PyPI and npm: see packages/server.py. What comes back was made by that
code, so it is checked here before it is used.
"""

import asyncio
import base64
import json
import random
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from deepagents.backends import StateBackend
from langchain_core.tools import BaseTool, ToolException, tool
from langgraph.prebuilt import ToolRuntime
from psycopg_pool import AsyncConnectionPool
from pydantic import Base64Bytes, BaseModel, Field, ValidationError

from loop_server.db import clean
from loop_server.given import give_tool
from loop_server.guard import Access

ACCESS = {
    "run_python": Access.ALLOW,
    "run_bash": Access.ALLOW,
    "give_files": Access.ALLOW,
}

INSTRUCTIONS = """

You can run Python with run_python and shell commands with run_bash, on the files of this
conversation. Use them for sums, dates, statistics and work on data and files, instead of working
them out yourself. People see only the files that you hand over with give_files."""

# How long to wait for a sandbox that is free, and for one to answer. It takes 150 seconds at most.
WAIT_SECONDS = 150
CALL_SECONDS = 170
SENT_BYTES = 40_000_000
ANSWER_BYTES = 16_000_000
# Of the files that one conversation keeps.
WORK_BYTES = 10_000_000
MAX_WORK_FILES = 500
# Of the files of an agent's skills that go along.
SKILL_BYTES = 15_000_000
MAX_FILES = 100
# Where the files of skills are, for the code as well as for the agent's own file tools.
SKILLS = "/skills/"
# What the harness moved out of the way. It goes along if there is room.
HARNESS = ("/large_tool_results/", "/conversation_history/")

NOT_THERE = "Code cannot be run: the sandbox is not running on this server."


class SandboxError(Exception):
    """The message is meant for the agent."""


class Result(BaseModel):
    status: Literal["finished", "failed", "too_slow", "busy", "ended"]
    output: str = Field(default="", max_length=25_000)
    files: dict[str, Base64Bytes] = Field(default={}, max_length=MAX_FILES)
    left_out: list[str] = Field(default=[], max_length=MAX_FILES)
    gone: list[str] = Field(default=[], max_length=MAX_WORK_FILES)


# Finds the files of the agent's skills when it runs something, by their path under SKILLS.
type Attach = Callable[[], Awaitable[Mapping[str, bytes]]]


async def run_code(
    folder: str,
    code: str,
    files: Mapping[str, bytes] | None = None,
    skills: Mapping[str, bytes] | None = None,
    language: Literal["python", "bash"] = "python",
) -> Result:
    """Run it in a sandbox that is free. Each has a socket in the folder."""
    request = await asyncio.to_thread(_request, code, files or {}, skills or {}, language)
    if len(request) > SENT_BYTES:
        raise SandboxError("Not run: the code and files are too large together.")
    give_up = time.monotonic() + WAIT_SECONDS
    pause = 0.3
    while True:
        sockets = list(Path(folder).glob("*.sock"))
        random.shuffle(sockets)
        reached = False
        for socket in sockets:
            try:
                reader, writer = await asyncio.open_unix_connection(socket)
            except OSError:
                continue  # Left behind by a sandbox that is gone.
            reached = True
            result = await _ask(reader, writer, request)
            if result.status != "busy":
                return result
        if not reached:
            raise SandboxError(NOT_THERE)
        if time.monotonic() > give_up:
            raise SandboxError("Not run: the sandbox is busy. Try again later.")
        await asyncio.sleep(pause)
        # Each try sends all of it again.
        pause = min(pause * 1.5, 2)


def _request(
    code: str, files: Mapping[str, bytes], skills: Mapping[str, bytes], language: str
) -> bytes:
    sent = {"files": files, "skills": skills}
    encoded = {
        name: {path: base64.b64encode(data).decode() for path, data in some.items()}
        for name, some in sent.items()
    }
    return json.dumps({"code": code, "language": language, **encoded}).encode()


async def _ask(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, request: bytes
) -> Result:
    try:
        async with asyncio.timeout(CALL_SECONDS):
            writer.write(request)
            await writer.drain()
            writer.write_eof()
            answer = bytearray()
            while chunk := await reader.read(65536):
                answer += chunk
                if len(answer) > ANSWER_BYTES:
                    raise SandboxError("The code sent back too much.")
        return Result.model_validate_json(bytes(answer))
    except TimeoutError:
        raise SandboxError("The sandbox did not answer in time.") from None
    except OSError:
        raise SandboxError("The sandbox stopped before it could answer.") from None
    except ValidationError:
        raise SandboxError("The sandbox sent back something unusable.") from None
    finally:
        writer.close()


def safe_path(name: str) -> str | None:
    """Where a file that the code made goes in the agent's files. None if the name is a trick."""
    path = PurePosixPath("/", name)
    plain = re.fullmatch(r"[^\x00-\x1f\x7f\\]{1,200}", name) and not name.startswith("/")
    return str(path) if plain and ".." not in path.parts and path.name else None


def sandbox_tools(
    folder: str, pool: AsyncConnectionPool, attach: Attach | None = None
) -> list[BaseTool]:
    """attach: finds the files of the agent's skills."""

    async def run(language: Literal["python", "bash"], code: str, runtime: ToolRuntime) -> str:
        if not folder:
            raise ToolException(NOT_THERE)
        backend = StateBackend()
        given, notes = _given(backend, runtime.state.get("files") or {})
        try:
            skills, too_much = _fitting(await attach() if attach else {}, code)
            if too_much:
                names = ", ".join(too_much)
                notes.append(
                    f"Without the files of these skills, as they are too large together: {names}. "
                    "To have them, name the skill in the code."
                )
            result = await run_code(folder, code, given, skills, language)
        except SandboxError as error:
            raise ToolException(str(error)) from None
        saved, removed, left_out = _keep(backend, given, result)
        return "\n".join([describe(result, saved, left_out, removed), *notes])

    @tool
    async def run_python(code: str, runtime: ToolRuntime) -> str:
        """Run Python 3.13 code in a sandbox and get what it prints.

        It starts in a folder with all your files of this conversation: "/data/sales.csv" is
        "data/sales.csv" there. Files that it makes, changes or removes there are then so among
        yours too. Nothing else is left for the next call, such as variables. The files of your
        skills are under /skills, as for read_file, and what is changed there is not kept.

        There are numpy, pandas, matplotlib, pillow, openpyxl, python-docx, python-pptx, pypdf,
        reportlab, lxml, beautifulsoup4, jinja2, markdown and pyyaml. Others can be
        installed from PyPI, each time in the same call that uses them:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "duckdb"], check=True).
        Nothing else on the internet can be reached. All of it may take 120 seconds.

        Args:
            code: The whole program. Print what you need to know.
        """
        return await run("python", code, runtime)

    @tool
    async def run_bash(command: str, runtime: ToolRuntime) -> str:
        """Run a Bash command or script in the same sandbox as run_python, with the same files.

        Use it to run the scripts of your skills, such as
        "python /skills/reports/scripts/fill.py data.csv", and to work with files. There are the
        usual commands, and python, uv, node, jq, zip, unzip and file. "pip install", "npm install"
        and "npx" get packages from PyPI and npm, and nothing else on the internet can be reached.
        What is installed is gone after the call, so install and use it in one. All of it may take
        120 seconds. Each call starts in the folder with your files.

        Args:
            command: The command, or several lines of a script.
        """
        return await run("bash", command, runtime)

    tools = [run_python, run_bash]
    for one in tools:
        one.handle_tool_error = True
    return [*tools, give_tool(pool)]


def _given(backend: StateBackend, files: Mapping[str, Any]) -> tuple[dict[str, bytes], list[str]]:
    """The files of the conversation, by their name in the sandbox, and what to say about others."""
    # Some of an earlier version of loop are where those of skills are now.
    paths = [path for path in files if not path.startswith(SKILLS) and safe_path(path.lstrip("/"))]
    found = [
        (one.path, one.content) for one in backend.download_files(paths) if one.content is not None
    ]
    found.sort(key=lambda one: (one[0].startswith(HARNESS), len(one[1])))
    given, without, room = {}, [], WORK_BYTES
    for path, data in found:
        if len(data) <= room and len(given) < MAX_WORK_FILES:
            given[path.lstrip("/")] = data
            room -= len(data)
        else:
            without.append(path)
    if not without:
        return given, []
    return given, [f"Not there for the code, as all is too large together: {_some(without)}"]


def _fitting(files: Mapping[str, bytes], code: str) -> tuple[dict[str, bytes], list[str]]:
    """The files of whole skills, as many as fit, and the names of the other skills."""
    by_skill: dict[str, dict[str, bytes]] = {}
    for path, data in files.items():
        by_skill.setdefault(path.split("/")[0], {})[path] = data
    fitting, without, room = {}, [], SKILL_BYTES
    for name in sorted(by_skill, key=lambda name: name not in code):
        size = sum(map(len, by_skill[name].values()))
        if size <= room:
            fitting |= by_skill[name]
            room -= size
        else:
            without.append(name)
    return fitting, without


def _keep(
    backend: StateBackend, given: Mapping[str, bytes], result: Result
) -> tuple[list[str], list[str], list[str]]:
    """Take over what the code did to the files. Says what is saved, removed and left out."""
    removed = [name for name in result.gone if name in given]
    for name in removed:
        backend.delete(f"/{name}")
    kept = {name: len(data) for name, data in given.items() if name not in removed}
    room = WORK_BYTES - sum(kept.values())
    saved, left_out = {}, list(result.left_out)
    for name, data in result.files.items():
        path, more = safe_path(name), len(data) - kept.get(name, 0)
        if path and not path.startswith((SKILLS, *HARNESS)) and more <= room:
            saved[path] = data
            room -= more
        else:
            left_out.append(name)
    if saved:
        backend.upload_files(list(saved.items()))
    return list(saved), [f"/{name}" for name in removed], left_out


def _some(names: list[str]) -> str:
    more = f" and {len(names) - 20} more" if len(names) > 20 else ""
    return ", ".join(repr(name[:200]) for name in names[:20]) + more


def describe(
    result: Result, saved: list[str], left_out: list[str], removed: list[str] | None = None
) -> str:
    lines = {
        "finished": [],
        "failed": ["The code ended with an error."],
        "too_slow": ["The code was stopped after 120 seconds."],
        "ended": ["The sandbox was ended, probably because the code used too much memory."],
    }[result.status]
    lines.append(clean(result.output).rstrip() or "It printed nothing.")
    if saved:
        lines.append(f"Saved: {', '.join(saved)}")
        lines.append("People get none of these until you hand them over with give_files.")
    if removed:
        lines.append(f"Removed: {', '.join(removed)}")
    if left_out:
        lines.append(
            f"Not saved, as a conversation keeps {WORK_BYTES // 1_000_000} MB and a call "
            f"{MAX_FILES} files: {_some(left_out)}"
        )
    return "\n".join(lines)
