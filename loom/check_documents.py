"""Checks the part that searches documents, with the made-up example. Run it in the worker:

docker compose exec -T worker python /config/loom/check_documents.py
"""

import asyncio
import os

from loop_server.config import Settings
from loop_server.documents import make_documents


async def main() -> None:
    documents = make_documents(Settings(_env_file=os.environ.get("LOOP_CONFIG_FILE", ".env")))
    found = (await documents.search("check@example.com", "photo of the damage"))["passages"]
    assert (found[0]["key"], found[0]["heading"]) == (
        "returns.md",
        "Returns at Example Mugs > Broken on arrival",
    ), found
    page = await documents.read("check@example.com", "support/hours.md", 0)
    assert "Paris time" in "".join(passage["text"] for passage in page["passages"]), page
    print("as expected")


asyncio.run(main())
