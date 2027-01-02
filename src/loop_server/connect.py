"""The pages that people come back to when they connect an account."""

import html
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import aiohttp
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from loop_server.config import Settings
from loop_server.connections import PAGE_PATH, RETURN_PATH, Connection, Connections
from loop_server.gmail import Gmail
from loop_server.google import GoogleRefused
from loop_server.microsoft import MicrosoftRefused
from loop_server.oauth import Failed, about_loop
from loop_server.people import as_person
from loop_server.signin import GMAIL, MAIL, SignIns

log = logging.getLogger(__name__)

# The address holds a code, so it must not be kept or passed on. Nor may another page show this one
# inside itself, to have people press its button without knowing.
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "form-action 'self'; frame-ancestors 'none'",
}


class WithoutQuery(logging.Filter):
    """Keeps the one-time codes in the addresses of sign-in pages out of the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                arg.partition("?")[0] if isinstance(arg, str) else arg for arg in record.args
            )
        return True


def mail_router(
    settings: Settings, sign_ins: SignIns, service: str = GMAIL, gmail: Callable[..., Gmail] = Gmail
):
    """For an inbox at one of the mail services."""
    router = APIRouter()
    mail = MAIL[service]
    sign_in = sign_ins.mail[service]
    again = f'Say "connect {service}" to loop in Slack to get a new link.'

    # Without the API key, as a browser opens it. The state in the link says who it is for.
    @router.get(mail.path, include_in_schema=False)
    async def finish(request: Request) -> PlainTextResponse:
        status, text = await connect(request)
        return PlainTextResponse(text, status, HEADERS)

    async def connect(request: Request) -> tuple[int, str]:
        query = request.query_params
        started = await sign_ins.take_link(query.get("state", ""), service)
        if started is None:
            return 400, f"This link has run out or was used already. {again}"
        person, verifier = started
        if "code" not in query:
            return 400, f"{mail.company} did not connect anything. {again}"
        try:
            tokens, addresses = await redeem(query["code"], verifier)
        except (GoogleRefused, MicrosoftRefused) as error:
            return 400, f"{error}. {again}"
        except Exception:
            log.exception("could not finish a sign-in for %s", mail.title)
            return 502, f"Something went wrong with the sign-in. {again}"
        # Else someone could pass their link on, and have another person's inbox as their own.
        if person not in map(as_person, addresses):
            return 403, (
                f"This link was for {person}, and you signed in as {addresses[0]}. Nothing was "
                f"connected. {again}"
            )
        await sign_ins.save(person, addresses[0], tokens, service)
        return 200, (
            f"{addresses[0]} is connected. New emails can now start an agent of yours, which can "
            f"save reply drafts in {mail.title} and never sends an email. If you have "
            f'none, ask loop for one. To undo this, say "disconnect {service}" to loop in Slack. '
            "You can close this page."
        )

    async def redeem(code: str, verifier: str) -> tuple[dict[str, Any], list[str]]:
        """The tokens to keep, and the addresses of whoever signed in."""
        if service != GMAIL:
            tokens = await sign_in.redeem(code, verifier)
            return tokens, await sign_in.addresses(tokens["access_token"])
        token = await sign_in.redeem(code, verifier)
        async with aiohttp.ClientSession(
            trust_env=True, timeout=aiohttp.ClientTimeout(total=30)
        ) as session:
            inbox = gmail(session, settings, token)
            await inbox.connect()
        return {"refresh_token": token}, [inbox.address]

    return router


PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Connect {name}</title>
<style>body {{ font: 1rem/1.5 system-ui; max-width: 34rem; margin: 4rem auto; padding: 0 1rem }}
button {{ font: inherit; padding: .5rem 1rem }}</style>
<h1>Connect {name} for {person}?</h1>
<p>loop will then use the {name} account that you just signed in with whenever it works for
<strong>{person}</strong>.</p>
<p>If that is not you, close this page. Someone may be trying to get into your account.</p>
<form method="post" action="{action}">{fields}<button>Yes, I am {person}</button></form>
</html>"""


def connection_router(connections: Connections):
    """For the systems that admins connected."""
    router = APIRouter()
    sign_ins = connections.sign_ins

    @router.get(PAGE_PATH, include_in_schema=False)
    async def about() -> JSONResponse:
        """What services can read here about loop, in place of a registration."""
        shown = about_loop(connections.redirect).model_dump(mode="json", exclude_none=True)
        return JSONResponse({"client_id": connections.page, **shown})

    async def find(state: str) -> tuple[str, Connection] | None:
        found = await sign_ins.whose_link(state)
        connection = await connections.of_service(found[1]) if found else None
        return (found[0], connection) if connection else None

    # Nothing is connected yet here. Else someone could send another person their own link, and get
    # into the account that this person then signs in with.
    @router.get(RETURN_PATH, include_in_schema=False)
    async def confirm(request: Request):
        query = {name: request.query_params.get(name) for name in ("state", "code", "iss")}
        found = await find(query["state"] or "")
        if found is None:
            text = 'This link has run out or was used already. Say "connect" again in Slack.'
            return PlainTextResponse(text, 400, HEADERS)
        person, connection = found
        if not query["code"]:
            text = f"{connection.name} did not connect anything. {_again(connection)}"
            return PlainTextResponse(text, 400, HEADERS)
        fields = "".join(
            f'<input type="hidden" name="{name}" value="{html.escape(one)}">'
            for name, one in query.items()
            if one is not None
        )
        page = PAGE.format(
            name=html.escape(connection.name),
            person=html.escape(person),
            action=RETURN_PATH,
            fields=fields,
        )
        return HTMLResponse(page, headers=HEADERS)

    @router.post(RETURN_PATH, include_in_schema=False)
    async def finish(request: Request) -> PlainTextResponse:
        body = (await request.body()).decode(errors="replace")
        given = {name: values[0] for name, values in parse_qs(body).items()}
        found = await find(given.get("state", ""))
        taken = found and await sign_ins.take_link(given["state"], found[1].service)
        if not taken:
            text = 'This link has run out or was used already. Say "connect" again in Slack.'
            return PlainTextResponse(text, 400, HEADERS)
        connection, (person, verifier) = found[1], taken
        try:
            code, issuer = given.get("code", ""), given.get("iss")
            await connections.finish(connection, person, code, verifier, issuer)
        except Failed as error:
            return PlainTextResponse(f"{error} {_again(connection)}", 400, HEADERS)
        except Exception:
            log.exception("could not finish a sign-in for %s", connection.name)
            text = f"Something went wrong with the sign-in. {_again(connection)}"
            return PlainTextResponse(text, 502, HEADERS)
        text = f"{connection.name} is connected for {person}. To undo this, say "
        text += f'"disconnect {connection.name}" to loop in Slack. You can close this page.'
        return PlainTextResponse(text, 200, HEADERS)

    return router


def _again(connection: Connection) -> str:
    return f'Say "connect {connection.name}" to loop in Slack to get a new link.'
