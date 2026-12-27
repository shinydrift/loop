"""Runs code that the agent writes, in the separate sandbox part. See sandbox/server.py.

The code gets only the files that the agent names, and has no network. What comes back was made by
that code, so it is checked here before it is used.
"""

import asyncio
import base64
import json
import random
import re
import time
from pathlib import Path, PurePosixPath
from typing import Literal

from deepagents.backends import StateBackend
from langchain_core.tools import BaseTool, ToolException, tool
from pydantic import BaseModel, Field, ValidationError

from loop_server.db import clean
from loop_server.guard import Access

ACCESS = {"run_python": Access.ALLOW}

INSTRUCTIONS = """

You can run Python with run_python. Use it for sums, dates, statistics and work on data, instead of
working them out yourself."""

# How long to wait for a sandbox that is free, and for one to answer. It takes 55 seconds at most.
WAIT_SECONDS = 60
CALL_SECONDS = 70
SENT_BYTES = 4_000_000
ANSWER_BYTES = 4_000_000
MAX_FILES = 20
SAVED_CHARACTERS = 1_000_000

NOT_THERE = "Code cannot be run: the sandbox is not running on this server."


class SandboxError(Exception):
    """The message is meant for the agent."""


class Result(BaseModel):
    status: Literal["finished", "failed", "too_slow", "busy", "ended"]
    output: str = Field(default="", max_length=25_000)
    files: dict[str, str] = Field(default={}, max_length=MAX_FILES)
    left_out: list[str] = Field(default=[], max_length=MAX_FILES)


async def run_code(folder: str, code: str, files: dict[str, bytes] | None = None) -> Result:
    """Run it in a sandbox that is free. Each has a socket in the folder."""
    sent = {path: base64.b64encode(data).decode() for path, data in (files or {}).items()}
    request = json.dumps({"code": code, "files": sent}).encode()
    if len(request) > SENT_BYTES:
        raise SandboxError("Not run: the code and files are larger than 3 MB together.")
    give_up = time.monotonic() + WAIT_SECONDS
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
        await asyncio.sleep(0.3)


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


def sandbox_tools(folder: str) -> list[BaseTool]:
    @tool
    async def run_python(code: str, files: list[str] | None = None) -> str:
        """Run Python 3.13 code in an empty sandbox and get what it prints.

        numpy and pandas are there. There is no internet and nothing can be installed. Each call
        starts afresh and may take 30 seconds. Text files that the code writes to its working
        directory are saved as yours: "out.csv" becomes "/out.csv".

        Args:
            code: The whole program. Print what you need to know.
            files: Paths of your files that it needs. "/data/sales.csv" is then "data/sales.csv"
                in the working directory.
        """
        if not folder:
            raise ToolException(NOT_THERE)
        backend = StateBackend()
        given = {}
        for file in backend.download_files(list(dict.fromkeys(files or []))):
            name = file.path.lstrip("/")
            if file.content is None or not safe_path(name):
                raise ToolException(f"Not run: there is no file {file.path}.")
            given[name] = file.content
        try:
            result = await run_code(folder, code, given)
        except SandboxError as error:
            raise ToolException(str(error)) from None
        saved, left_out, room = {}, list(result.left_out), SAVED_CHARACTERS
        for name, text in result.files.items():
            path = safe_path(name)
            if path and len(text) <= room:
                saved[path] = clean(text).encode(errors="replace")
                room -= len(text)
            else:
                left_out.append(name)
        if saved:
            backend.upload_files(list(saved.items()))
        return describe(result, list(saved), left_out)

    run_python.handle_tool_error = True
    return [run_python]


def describe(result: Result, saved: list[str], left_out: list[str]) -> str:
    lines = {
        "finished": [],
        "failed": ["The code ended with an error."],
        "too_slow": ["The code was stopped after 30 seconds."],
        "ended": ["The sandbox was ended, probably because the code used too much memory."],
    }[result.status]
    lines.append(clean(result.output).rstrip() or "It printed nothing.")
    if saved:
        lines.append(f"Saved: {', '.join(saved)}")
    if left_out:
        names = ", ".join(repr(name[:200]) for name in left_out[:MAX_FILES])
        lines.append(f"Not saved, as only text up to 1 MB and {MAX_FILES} files is: {names}")
    return "\n".join(lines)
