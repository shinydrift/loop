"""The team's documents, such as policies and a handbook, for agents to search.

They are in a Loom of their own, which finds the parts of a document that hold the words. Whoever
runs the server chooses the folder, and everyone who uses an agent with "documents" can read all of
it. So, unlike with GitHub, nobody's own access is used and the conversation stays open to others.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg_pool import AsyncConnectionPool

from loop_server.config import Settings
from loop_server.db import note_outside_text
from loop_server.guard import current_run_id
from loop_server.loom import Unavailable, ask_loom

# As in loom/documents/loom.yaml.
AUDIENCE = "documents"
CALL_SECONDS = 30
# Of up to 1,200 characters each.
PASSAGES = 6

INSTRUCTIONS = """

You can search the team's documents. When a question may be answered there, search before you
answer, and say which document and heading the answer is from. If they do not answer it, say so
instead of guessing."""

# For the assistant.
ABOUT = """

The team has documents, such as policies and handbook pages, which you cannot read yourself. When a
question may be answered there, such as about rules, limits or how things are done here, first ask
an agent that has "documents" in its tools. If there is none, say that you cannot look it up, and
that an agent can be made for it."""


@dataclass(frozen=True)
class Documents:
    url: str
    key_file: Path

    async def search(self, person: str | None, words: str) -> dict[str, Any]:
        return await self._call(
            "search_document_passages", {"text": words, "limit": PASSAGES}, person
        )

    async def read(self, person: str | None, document: str, start: int) -> dict[str, Any]:
        arguments = {"key": document, "offset": start, "limit": PASSAGES}
        return await self._call("list_document_passages", arguments, person)

    async def _call(
        self, name: str, arguments: dict[str, Any], person: str | None
    ) -> dict[str, Any]:
        return await ask_loom(
            self.url, self.key_file, AUDIENCE, person, name, arguments, CALL_SECONDS
        )


def make_documents(settings: Settings) -> Documents | None:
    if not settings.documents_url:
        return None
    return Documents(settings.documents_url, settings.loom_key_file)


def document_tools(pool: AsyncConnectionPool, documents: Documents) -> list[BaseTool]:
    async def begin(run_id: UUID) -> str | None:
        """Whom the run works for. What it reads may have been written by anyone."""
        async with pool.connection() as conn:
            await note_outside_text(conn, run_id, "documents")
            cur = await conn.execute("select requested_by from runs where id = %s", (run_id,))
            return (await cur.fetchone())["requested_by"]

    @tool
    async def search_documents(words: str, runtime: ToolRuntime) -> str:
        """Find the parts of the team's documents that hold these words, best first.

        It looks for the words as they are, without other forms or words that mean the same. So if
        nothing fits, try others: "holiday" as well as "leave", "refunds" as well as "refund".

        Args:
            words: The words to look for. A part need not hold all of them.
        """
        person = await begin(current_run_id(runtime))
        try:
            result = await documents.search(person, words)
        except Unavailable as error:
            return _failed(error)
        parts = [
            {
                "document": found["key"],
                "title": found["title"],
                "heading": found["heading"],
                "part": found["position"],
                "text": found["text"],
            }
            for found in result["passages"]
        ]
        return json.dumps(parts, ensure_ascii=False) if parts else "No document holds these words."

    @tool
    async def read_document(document: str, runtime: ToolRuntime, start: int = 0) -> str:
        """Read a document in order, a few parts at a time, such as around one that you found.

        Args:
            document: As in the result of search_documents.
            start: The part to begin with. 0 is the beginning.
        """
        person = await begin(current_run_id(runtime))
        try:
            page = await documents.read(person, document, start)
        except Unavailable as error:
            return _failed(error)
        if not page["found"]:
            return "There is no such document."
        text = "".join(part["text"] for part in page["passages"])
        after = start + page["count"]
        rest = f"It goes on at part {after}." if page["hasMore"] else "This is its end."
        return f"{page['title']}, from part {start} of {page['total']}:\n\n{text}\n\n[{rest}]"

    return [search_documents, read_document]


def _failed(error: Unavailable) -> str:
    return f"The documents could not be searched. Say so. Loom said: {error}"
