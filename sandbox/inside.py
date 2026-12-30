"""Runs in the sandbox, next to the code: puts the files in place, runs it, and collects the rest.

The code runs as the same user and could tamper with this, so the limits here are for tidy answers.
The ones that protect loop are in server.py and in the worker.
"""

import base64
import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

# The files of the conversation. What the code changes here goes back.
WORK = Path(os.environ.get("SANDBOX_WORK", "/work"))
# What comes with the agent's skills. It is there afresh each time, and nothing goes back.
SKILLS = Path(os.environ.get("SANDBOX_SKILLS", "/skills"))
SCRATCH = Path(os.environ.get("SANDBOX_SCRATCH", "/tmp"))
CODE_SECONDS = float(os.environ.get("SANDBOX_SECONDS", 120))
# Of the output, this much from the start and as much from the end.
OUTPUT_BYTES = 10_000
MAX_FILES = 100
MAX_FILE_BYTES = 10_000_000
# Installed packages and the like, which are no work of the code.
NOT_WORK = ("__pycache__", ".git", "node_modules", ".venv")
# Where packages come from. See packages/server.py. server.py sets pip, uv and npm to this port.
PACKAGES = "/run/packages/packages.sock"
PACKAGES_PORT = 3141


def main() -> None:
    request = json.load(sys.stdin)
    given = place(request["files"], WORK)
    place(request.get("skills", {}), SKILLS)
    is_bash = request.get("language") == "bash"
    script = SCRATCH / ("code.sh" if is_bash else "code.py")
    script.write_text(request["code"])
    offer_packages()
    # To a file and not a pipe, so that endless output fills this small disk and nothing else.
    with (SCRATCH / "output").open("w+b") as output:
        process = subprocess.Popen(
            ["bash" if is_bash else sys.executable, script],
            cwd=WORK,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            status = "finished" if process.wait(CODE_SECONDS) == 0 else "failed"
        except subprocess.TimeoutExpired:
            status = "too_slow"
        try:
            os.killpg(process.pid, signal.SIGKILL)  # Also what it left running.
        except ProcessLookupError:
            pass
        text = shorten(output)
    files, left_out = collect(given)
    gone = [path for path in given if not os.path.lexists(WORK / path)]
    answer = {"status": status, "output": text, "files": files, "left_out": left_out, "gone": gone}
    json.dump(answer, sys.stdout)


def offer_packages() -> None:
    """Make the socket look like a web server on this computer, as pip and npm know no sockets."""
    # Python only looks here for packages if it is there when Python starts.
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    Path(SCRATCH, ".local/lib", version, "site-packages").mkdir(parents=True, exist_ok=True)
    if not os.path.exists(PACKAGES):
        return
    server = socket.create_server(("127.0.0.1", PACKAGES_PORT), backlog=64)
    threading.Thread(target=_serve_packages, args=[server], daemon=True).start()


def _serve_packages(server: socket.socket) -> None:
    select.select([server], [], [])
    # Only now, as most code installs nothing and this takes a while to load.
    import asyncio

    async def copy(reader, writer) -> None:
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
            writer.write_eof()
        except OSError:
            writer.close()

    async def connect(reader, writer) -> None:
        try:
            there, back = await asyncio.open_unix_connection(PACKAGES)
            sending = asyncio.create_task(copy(reader, back))
            await copy(there, writer)
            sending.cancel()
            back.close()
        except OSError:
            pass
        finally:
            writer.close()

    async def serve() -> None:
        async with await asyncio.start_server(connect, sock=server) as running:
            await running.serve_forever()

    asyncio.run(serve())


def place(files: dict[str, str], folder: Path) -> dict[str, bytes]:
    """Put them there, and say what is in each."""
    given = {path: base64.b64decode(data) for path, data in files.items()}
    for path, data in given.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        # Whether it was a program is not kept, but its first line tells.
        if data.startswith(b"#!"):
            target.chmod(0o755)
    return given


def shorten(output) -> str:
    size = output.seek(0, os.SEEK_END)
    output.seek(0)
    if size <= 2 * OUTPUT_BYTES:
        return output.read().decode(errors="replace")
    start = output.read(OUTPUT_BYTES).decode(errors="replace")
    output.seek(size - OUTPUT_BYTES)
    end = output.read().decode(errors="replace")
    return f"{start}\n[... {size - 2 * OUTPUT_BYTES} bytes left out ...]\n{end}"


def collect(given: dict[str, bytes]) -> tuple[dict[str, str], list[str]]:
    """The files that the code made or changed, and the names of what does not fit."""
    files, left_out, room = {}, [], MAX_FILE_BYTES
    for folder, folders, names in os.walk(WORK):
        folders[:] = sorted(name for name in folders if name not in NOT_WORK)
        for name in sorted(names):
            path = Path(folder, name)
            relative = str(path.relative_to(WORK))
            if path.is_symlink() or not path.is_file():
                continue
            try:
                size = path.stat().st_size
                if size == len(given.get(relative, b"")) and path.read_bytes() == given.get(
                    relative
                ):
                    continue
                if size <= room and len(files) < MAX_FILES:
                    files[relative] = base64.b64encode(path.read_bytes()).decode()
                    room -= size
                    continue
            except OSError:
                pass  # The code took away the right to read it.
            if len(left_out) < MAX_FILES:
                left_out.append(relative)
    return files, left_out


if __name__ == "__main__":
    main()
