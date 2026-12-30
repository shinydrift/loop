"""Fetches the files that people attach in Slack. The app needs the permission files:read."""

import logging
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from loop_server.received import TOO_LARGE, NotFetched, Wanted

log = logging.getLogger(__name__)

# The token of the app goes to no other place.
HOSTS = ("https://files.slack.com",)
SECONDS = 60
NO_PERMISSION = (
    "Slack did not give it out. The Slack app probably needs the permission files:read, which "
    "whoever set up the app can add"
)


def name_of(file: Mapping[str, Any]) -> str:
    return file.get("name") or file.get("title") or "file"


def wanted(client: AsyncWebClient, files: Sequence[Mapping[str, Any]]) -> list[Wanted]:
    def one(file: Mapping[str, Any]) -> Wanted:
        async def fetch(most: int) -> bytes:
            return await _fetch(client, file, most)

        return Wanted(name_of(file), file.get("size") or 0, fetch)

    return [one(file) for file in files]


async def _fetch(client: AsyncWebClient, file: Mapping[str, Any], most: int) -> bytes:
    if file.get("file_access") == "check_file_info":
        # From another company, in a shared channel. The message says only that there is one.
        try:
            file = (await client.files_info(file=file["id"]))["file"]
        except SlackApiError as error:
            log.warning("could not look up a Slack file: %s", error.response["error"])
            raise NotFetched(NO_PERMISSION) from None
    if file.get("mode") == "tombstone":
        raise NotFetched("it was deleted in Slack")
    if file.get("is_external") or file.get("mode") == "external":
        raise NotFetched("it is kept outside Slack, such as in Google Drive")
    if (file.get("size") or 0) > most:
        raise NotFetched(TOO_LARGE)
    url = file.get("url_private_download") or file.get("url_private") or ""
    parts = urlsplit(url)
    if f"{parts.scheme}://{parts.netloc}" not in HOSTS:
        raise NotFetched("Slack did not say where it is")
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=SECONDS)) as session,
        session.get(
            url,
            headers={"Authorization": f"Bearer {client.token}"},
            # Without the permission, Slack sends people to a page to sign in.
            allow_redirects=False,
            proxy=client.proxy,
            ssl=client.ssl or True,
        ) as answer,
    ):
        is_page = answer.content_type == "text/html" and file.get("mimetype") != "text/html"
        if answer.status != 200 or is_page:
            log.warning("Slack answered %s for a file", answer.status)
            raise NotFetched(NO_PERMISSION)
        data = bytearray()
        async for chunk in answer.content.iter_chunked(65536):
            data += chunk
            if len(data) > most:
                raise NotFetched(TOO_LARGE)
        return bytes(data)
