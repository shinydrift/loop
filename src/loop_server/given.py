"""Files that agents hand over, for people to download with the answer.

An agent's own files stay in its conversation, where nobody else sees them. What it hands over with
give_files is copied here, as it is then. Whoever can see the answer can download the files with it:
in the web application, through the API, and in Slack. If the assistant asked another agent, what
that one handed over belongs to the assistant's answer.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from deepagents.backends import StateBackend
from langchain_core.tools import BaseTool, ToolException, tool
from langgraph.prebuilt import ToolRuntime
from psycopg_pool import AsyncConnectionPool

from loop_server.guard import current_run_id

# With one answer.
MAX_FILES = 20
MAX_BYTES = 20_000_000


@dataclass(frozen=True)
class Given:
    id: UUID
    name: str
    size: int

    @property
    def short(self) -> str:
        """What the file is saved as."""
        return PurePosixPath(self.name).name


async def files_with(conn, runs: Iterable[UUID]) -> dict[UUID, list[Given]]:
    """What came with the answers of these runs, which can be of agents that they asked."""
    found: dict[UUID, list[Given]] = {}
    cur = await conn.execute(
        "select coalesce(r.asked_by, r.id) as answer, r.id as run, f.id, f.name, "
        "length(f.data) as size from given_files f join runs r on r.id = f.run_id "
        "where r.id = any(%(ids)s) or r.asked_by = any(%(ids)s) order by f.given_at, f.name",
        {"ids": list(runs)},
    )
    for row in await cur.fetchall():
        for run in {row["answer"], row["run"]}:
            found.setdefault(run, []).append(Given(row["id"], row["name"], row["size"]))
    return found


async def contents(conn, files: Sequence[Given]) -> dict[UUID, bytes]:
    cur = await conn.execute(
        "select id, data from given_files where id = any(%s)", ([one.id for one in files],)
    )
    return {row["id"]: row["data"] for row in await cur.fetchall()}


def give_tool(pool: AsyncConnectionPool) -> BaseTool:
    @tool
    async def give_files(paths: list[str], runtime: ToolRuntime) -> str:
        """Hand files to the person, who can then download them with your answer.

        They see none of your files otherwise, and cannot open their paths. Use it for what they
        asked for, such as a report, a table or a chart, and not for what you only needed on the
        way. In your answer, name the files and do not repeat what is in them.

        Args:
            paths: Of files in this conversation, such as "/out/report.docx". If you change one
                afterwards, hand it over again.
        """
        saved = _read(runtime.state.get("files") or {}, paths)
        run_id = current_run_id(runtime)
        async with pool.connection() as conn, conn.transaction():
            # So that two calls at once cannot pass the limit together.
            await conn.execute("select 1 from runs where id = %s for update", (run_id,))
            cur = await conn.execute(
                "select count(*) as files, coalesce(sum(length(data)), 0) as size "
                "from given_files where run_id = %s and name <> all(%s)",
                (run_id, list(saved)),
            )
            before = await cur.fetchone()
            if (
                before["files"] + len(saved) > MAX_FILES
                or before["size"] + sum(map(len, saved.values())) > MAX_BYTES
            ):
                raise ToolException(
                    f"Not handed over. With one answer go {MAX_FILES} files and "
                    f"{MAX_BYTES // 1_000_000} MB. Put many files into one zip file."
                )
            for name, data in saved.items():
                await conn.execute(
                    "insert into given_files (run_id, name, data) values (%s, %s, %s) "
                    "on conflict (run_id, name) do update set data = excluded.data",
                    (run_id, name, data),
                )
        return f"The person gets these with your answer: {', '.join(saved)}"

    give_files.handle_tool_error = True
    return give_files


def _read(files: Mapping[str, Any], paths: Sequence[str]) -> dict[str, bytes]:
    wanted = list(dict.fromkeys("/" + path.lstrip("/") for path in paths))
    missing = [path for path in wanted if path not in files]
    if missing or not wanted:
        there = ", ".join(sorted(files)[:50]) or "none"
        raise ToolException(
            f"Not handed over. There is no file {', '.join(missing)[:500]}. Your files: {there}"
        )
    read = {one.path: one.content for one in StateBackend().download_files(wanted)}
    if unread := [path for path in wanted if read.get(path) is None]:
        raise ToolException(f"Not handed over. These cannot be read: {', '.join(unread)}")
    return {path.lstrip("/"): read[path] for path in wanted}
