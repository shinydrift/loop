"""Checks the part that keeps what agents know, with two made-up agents. Run it in the worker:

docker compose exec -T worker python /config/loom/check_knowledge.py save     # then restart it
docker compose exec -T worker python /config/loom/check_knowledge.py remove
"""

import asyncio
import os
import sys
from uuid import UUID

from loop_server.config import Settings
from loop_server.knowledge import Unavailable, make_knowledge

ONE, OTHER = UUID(int=1), UUID(int=2)
PERSON, ENTRY, TEXT = "check@example.com", "check", "Only for this check."


async def main(step: str) -> None:
    knowledge = make_knowledge(Settings(_env_file=os.environ.get("LOOP_CONFIG_FILE", ".env")))
    if step == "save":
        await knowledge.add(ONE, PERSON, ENTRY, TEXT)
    assert [entry.text for entry in await knowledge.entries(ONE, PERSON)] == [TEXT]
    assert await knowledge.entries(OTHER, PERSON) == []
    try:
        await knowledge.remove(OTHER, PERSON, ENTRY)
    except Unavailable:
        pass
    else:
        raise AssertionError("another agent could remove it")
    # loop never asks for this. Loom has to refuse it all the same.
    values = {"knowledgeId": "for another", "agent": str(OTHER), "text": TEXT, "addedBy": PERSON}
    try:
        await knowledge._change("run_add_knowledge", values, ONE, PERSON)
    except Unavailable as error:
        assert "own-knowledge" in str(error), error
    else:
        raise AssertionError("an agent could add something for another one")
    if step == "remove":
        await knowledge.remove(ONE, PERSON, ENTRY)
        assert await knowledge.entries(ONE, PERSON) == []
    print(f"{step}: as expected")


asyncio.run(main(sys.argv[1]))
