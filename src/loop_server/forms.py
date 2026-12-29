"""Forms that people send from the pages of the web application.

Each carries the key of the person's visit, so that no other site can send one for them.
"""

import secrets
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs

from fastapi import Request
from fastapi.responses import Response

from loop_server.visits import Visitor

# More than all that an agent can be made of.
MAX_BYTES = 100_000

type Form = dict[str, list[str]]


class BadForm(Exception):
    def __init__(self, text: str, status: int) -> None:
        super().__init__(text)
        self.status = status


async def read(request: Request, visitor: Visitor) -> Form:
    """What this visitor sent. Raises BadForm."""
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > MAX_BYTES:
            raise BadForm("That is too much text.", 413)
    try:
        form = parse_qs(body.decode(), keep_blank_values=True, max_num_fields=1_000)
    except ValueError:
        raise BadForm("That form cannot be read.", 400) from None
    # Browsers send each line of a text with the line ends of Windows.
    form = {name: [one.replace("\r\n", "\n") for one in some] for name, some in form.items()}
    key = visitor.form_key.encode()
    if not key or not secrets.compare_digest(first(form, "key").encode(), key):
        text = "This page is from an earlier visit. Go back, load it again and try once more."
        raise BadForm(text, 403)
    return form


def reader(
    page: Callable[..., Response],
    visitor_of: Callable[[Request], Awaitable[Visitor | None]],
    signed_out: Callable[[Request], Response],
) -> Callable[[Request], Awaitable[tuple[Visitor, Form] | Response]]:
    async def sent(request: Request) -> tuple[Visitor, Form] | Response:
        """Who sent a form, and what is in it. Or else what to answer."""
        visitor = await visitor_of(request)
        if visitor is None:
            return signed_out(request)
        try:
            return visitor, await read(request, visitor)
        except BadForm as error:
            title = "That did not work"
            return page("note", error.status, visitor, title=title, text=str(error))

    return sent


def first(form: Form, name: str) -> str:
    return form[name][0] if form.get(name) else ""
