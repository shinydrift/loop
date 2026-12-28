"""The loop-server command. Runs one part, and restarts it when the settings file changes.

The file is checked before the running part is touched, so a broken edit changes nothing. With
no settings file, as when a host sets environment variables itself, the part just runs.
"""

import asyncio
import logging
import os
import signal
import sys
from collections.abc import Mapping
from io import StringIO
from pathlib import Path

from dotenv import dotenv_values

log = logging.getLogger(__name__)

# The parts that keep running. Everything else reads the file once and ends by itself.
WATCHED = ("api", "ui", "worker", "slack", "email", "github")
# Set for the process that does the work, so that it does not start another one.
CHILD = "LOOP_SUPERVISED"

LOOK_SECONDS = 2
CHECK_SECONDS = 90
STOP_SECONDS = 30


def main() -> None:
    args = sys.argv[1:]
    path = Path(os.environ.get("LOOP_CONFIG_FILE", ".env"))
    managed = "LOOP_CONFIG_FILE" in os.environ or path.exists()
    if CHILD not in os.environ and managed:
        if args and args[0] in WATCHED and not {"-h", "--help"} & set(args):
            logging.basicConfig(
                level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
            )
            sys.exit(asyncio.run(supervise(args, path)))
        os.environ.update(environment(read(path)))
    # Not at the top, as the watching process has no use for all that this loads.
    from loop_server.cli import main as run

    run()


def read(path: Path) -> dict[str, str]:
    """The settings in the file. A missing file has none."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    values = dotenv_values(stream=StringIO(text), interpolate=False)
    return {name: value for name, value in values.items() if value is not None}


def environment(settings: Mapping[str, str]) -> dict[str, str]:
    # What the host sets wins, such as the address of the database in Docker Compose.
    return {**settings, **os.environ}


async def supervise(args: list[str], path: Path) -> int:
    """Keep one part running on the newest settings that work. Returns its exit code."""
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    child = None
    tried = None
    seen = _look(path)
    while not stop.is_set():
        found = _look(path)
        # Wait until the file is the same twice, as it may still be being written.
        if found is not None and found == seen and found != tried:
            tried = found
            if problem := await check(args[0], environment(found)):
                state = "still running with the earlier ones" if child else "waiting for a fix"
                log.error("%s: the settings do not work, %s.\n%s", args[0], state, problem)
            else:
                if child:
                    log.info("%s: the settings changed, restarting", args[0])
                    await _end(child)
                child = await _start(args, environment(found))
        seen = found
        waiting = [asyncio.create_task(stop.wait())]
        if child:
            waiting.append(asyncio.create_task(child.wait()))
        await asyncio.wait(waiting, timeout=LOOK_SECONDS, return_when=asyncio.FIRST_COMPLETED)
        for task in waiting:
            task.cancel()
        if child and child.returncode is not None and not stop.is_set():
            # It ended by itself. Whatever runs this command decides about starting again.
            return child.returncode or 1
    if child:
        await _end(child)
    return 0


def _look(path: Path) -> dict[str, str] | None:
    try:
        return read(path)
    except (OSError, UnicodeDecodeError) as error:
        log.error("could not read %s: %s", path, error)
        return None


async def check(part: str, env: Mapping[str, str]) -> str | None:
    """What is wrong with the settings for a part, or None. Uses a process of its own."""
    process = await _start(["check", part], env, stdout=asyncio.subprocess.PIPE)
    try:
        async with asyncio.timeout(CHECK_SECONDS):
            output, _ = await process.communicate()
    except TimeoutError:
        await _end(process)
        return "The check took too long."
    return None if process.returncode == 0 else output.decode().strip() or "The check failed."


async def _start(args: list[str], env: Mapping[str, str], **options) -> asyncio.subprocess.Process:
    command = [sys.executable, "-m", "loop_server.supervise", *args]
    return await asyncio.create_subprocess_exec(*command, env={**env, CHILD: "1"}, **options)


async def _end(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.terminate()
        try:
            async with asyncio.timeout(STOP_SECONDS):
                await process.wait()
        except TimeoutError:
            process.kill()
            await process.wait()


if __name__ == "__main__":
    main()
