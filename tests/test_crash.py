"""The phase 1 promise: a killed worker's run is finished by another."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path


def start_worker(log_file: Path, mode: str, database_url: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, str(Path(__file__).parent / "scripted.py"), str(log_file), *mode.split()],
        env={**os.environ, "LOOP_DATABASE_URL": database_url},
    )


async def until(check, timeout: float = 40):
    async with asyncio.timeout(timeout):
        while not (value := await check()):
            await asyncio.sleep(0.1)
        return value


async def test_killed_run_is_finished_by_another_worker(queue, database_url, tmp_path):
    log_file = tmp_path / "steps.log"
    run = await queue.enqueue("do the work")

    async def reached_second_step():
        return log_file.exists() and "second" in log_file.read_text()

    async def finished():
        current = await queue.get(run.id)
        return current if current.finished_at else None

    first = start_worker(log_file, "hang", database_url)
    try:
        await until(reached_second_step)
    finally:
        first.kill()
        first.wait()
    assert (await queue.get(run.id)).status == "running"

    second = start_worker(log_file, "normal", database_url)
    try:
        done = await until(finished)
    finally:
        second.kill()
        second.wait()

    assert (done.status, done.output, done.attempt) == ("succeeded", "answer 1: do the work", 2)
    # The saved step is not repeated; the step that was cut off is.
    assert log_file.read_text().split() == ["first", "second", "second"]
