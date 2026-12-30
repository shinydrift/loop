"""Forms that people send from the pages of the web application.

Each carries the key of the person's visit, so that no other site can send one for them.
"""

import asyncio
import binascii
import secrets
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs

from fastapi import Request
from fastapi.responses import Response
from pydantic import Base64Bytes, BaseModel, ValidationError

from loop_server.visits import Visitor

# More than all that an agent can be made of.
MAX_BYTES = 400_000
# More than the files of a skill as they are sent, which makes them a third longer.
MAX_UPLOAD_BYTES = 15_000_000

type Form = dict[str, list[str]]


class BadForm(Exception):
    def __init__(self, text: str, status: int) -> None:
        super().__init__(text)
        self.status = status


async def read(request: Request, visitor: Visitor) -> Form:
    """What this visitor sent. Raises BadForm."""
    body = await body_of(request, MAX_BYTES, "That is too much text.")
    try:
        form = parse_qs(body.decode(), keep_blank_values=True, max_num_fields=1_000)
    except ValueError:
        raise BadForm("That form cannot be read.", 400) from None
    # Browsers send each line of a text with the line ends of Windows.
    form = {name: [one.replace("\r\n", "\n") for one in some] for name, some in form.items()}
    _check_key(first(form, "key"), visitor)
    return form


class Upload(BaseModel):
    """Files that somebody picked, and what they are for."""

    key: str
    # "new" for a skill, "replace" for all of the one with this name, "files" for some of its files.
    do: str
    name: str = ""
    seen: str = ""
    files: dict[str, Base64Bytes] = {}
    remove: list[str] = []


async def read_upload(request: Request, visitor: Visitor) -> Upload:
    """What this visitor sent, as JSON. Raises BadForm."""
    body = await body_of(request, MAX_UPLOAD_BYTES, "These files are too large together.")
    try:
        upload = await asyncio.to_thread(Upload.model_validate_json, bytes(body))
    except (ValidationError, binascii.Error):
        raise BadForm("These files cannot be read.", 400) from None
    _check_key(upload.key, visitor)
    return upload


async def body_of(request: Request, most: int, problem: str) -> bytearray:
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > most:
            raise BadForm(problem, 413)
    return body


def _check_key(sent: str, visitor: Visitor) -> None:
    key = visitor.form_key.encode()
    if not key or not secrets.compare_digest(sent.encode(), key):
        text = "This page is from an earlier visit. Go back, load it again and try once more."
        raise BadForm(text, 403)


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
