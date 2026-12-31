"""Checks changes to the example data, with a made-up order. Run it in the worker, on a server where
the order may stay:

docker compose exec -T worker python /config/loom/check_changes.py make     # then restart Loom
docker compose exec -T worker python /config/loom/check_changes.py again
"""

import asyncio
import os
import sys

from loop_server.changes import Changes, ask_what_changed
from loop_server.config import Settings
from loop_server.loom import AUDIENCE, Unavailable, ask_loom, make_loom

ORDER = {"orderId": "check", "customer": "c1", "total": "12.50"}
TICKET = {"ticket": "t2", "newStatus": "resolved"}


async def main(step: str) -> None:
    loom = make_loom(Settings(_env_file=os.environ.get("LOOP_CONFIG_FILE", ".env")))

    async def ask(name, **values):
        person = "check@example.com"
        return await ask_loom(loom.url, loom.key_file, AUDIENCE, person, name, values, 30)

    async def run(name, values, only_look=False):
        result = await ask(f"run_{name}", parameters=values, dryRun=only_look)
        return result["status"], [one["code"] for one in result["failures"]]

    if step == "make":
        assert await run("record_order", ORDER, only_look=True) == ("previewed", [])
        assert not (await ask("get_order", key="check"))["found"]
        assert await run("record_order", ORDER) == ("applied", [])
        # Loom tells what changed since, and by which change.
        async with Changes(None, loom).connected("check@example.com") as client:
            start = await ask_what_changed(client, "SupportTicket", ["t2"], None)
            made = await ask(
                "run_set_ticket_status", parameters=TICKET, dryRun=False, reason="Only a check"
            )
            assert made["status"] == "applied", made
            found = await ask_what_changed(client, "SupportTicket", ["t2"], start.cursor)
        [event] = found.events
        assert event["data"]["properties"] == ["status"], event
        source = {
            "kind": "action",
            "editId": made["editId"],
            "action": "setTicketStatus",
            "by": "loop#check@example.com",
            "program": "loop",
            "reason": "Only a check",
        }
        assert event["data"]["source"] == source, event
    # Who did it and why can be looked up later.
    past = await ask("list_object_changes", objectType="SupportTicket", key="t2", limit=1)
    assert past["changes"][0]["source"]["reason"] == "Only a check", past
    assert (await ask("get_order", key="check"))["object"]["total"] == "12.50"
    assert (await ask("get_support_ticket", key="t2"))["object"]["status"] == "resolved"
    assert await run("record_order", ORDER) == ("refused", ["object_exists"])
    assert await run("set_ticket_status", TICKET) == ("refused", ["validation_failed"])
    for name in ("run_delete_ticket", "run_forget_customer"):
        try:
            await ask(name, parameters={})
        except Unavailable as error:
            assert "unknown tool" in str(error).lower(), error
        else:
            raise AssertionError(f"{name} is there")
    print(f"{step}: as expected")


asyncio.run(main(sys.argv[1]))
