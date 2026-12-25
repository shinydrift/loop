"""The page that Google sends people back to when they connect their Gmail."""

import logging
from collections.abc import Callable

import aiohttp
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from loop_server.config import Settings
from loop_server.gmail import Gmail
from loop_server.google import GoogleRefused
from loop_server.people import as_person
from loop_server.signin import GMAIL, GMAIL_PATH, SignIns

log = logging.getLogger(__name__)

AGAIN = 'Say "connect gmail" to loop in Slack to get a new link.'


def gmail_router(settings: Settings, sign_ins: SignIns, gmail: Callable[..., Gmail] = Gmail):
    router = APIRouter()

    # Without the API key, as a browser opens it. The state in the link says who it is for.
    @router.get(GMAIL_PATH, include_in_schema=False)
    async def finish(request: Request) -> PlainTextResponse:
        status, text = await connect(request)
        # The address holds a code, so it must not be kept or passed on.
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        return PlainTextResponse(text, status, headers)

    async def connect(request: Request) -> tuple[int, str]:
        query = request.query_params
        started = await sign_ins.take_link(query.get("state", ""), GMAIL)
        if started is None:
            return 400, f"This link has run out or was used already. {AGAIN}"
        person, verifier = started
        if "code" not in query:
            return 400, f"Google did not connect anything. {AGAIN}"
        try:
            token = await sign_ins.gmail.redeem(query["code"], verifier)
            async with aiohttp.ClientSession(
                trust_env=True, timeout=aiohttp.ClientTimeout(total=30)
            ) as session:
                inbox = gmail(session, settings, token)
                await inbox.connect()
        except GoogleRefused as error:
            return 400, f"{error}. {AGAIN}"
        except Exception:
            log.exception("could not finish a Gmail sign-in")
            return 502, f"Something went wrong with the sign-in. {AGAIN}"
        # Else someone could pass their link on, and have another person's inbox as their own.
        if as_person(inbox.address) != person:
            return 403, (
                f"This link was for {person}, and you signed in as {inbox.address}. Nothing was "
                f"connected. {AGAIN}"
            )
        await sign_ins.save(person, inbox.address, {"refresh_token": token}, GMAIL)
        return 200, (
            f"{inbox.address} is connected. I will save reply drafts in Gmail for new emails, and "
            'never send them. To undo this, say "disconnect gmail" to loop in Slack. You can '
            "close this page."
        )

    return router
