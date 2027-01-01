"""Hands the pages of the web application to browsers.

The first answer is a small HTML page that holds the data of one page and loads the program that
shows it. From then on, that program asks for the data alone, with the header below. What was built
from web/ is in the folder static, and nothing is loaded from anywhere else.
"""

import html
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from loop_server.connect import HEADERS

STATIC = Path(__file__).parent / "static"
# Forms of other sites cannot send a header, and scripts of theirs may not without being asked.
DATA_ONLY = b"x-loop-data"
# Only scripts and styles from here. The data in the page is no script, and nothing in it runs.
# Charts and menus set their sizes and places as styles on single elements.
PAGE_HEADERS = {
    **HEADERS,
    "Vary": "X-Loop-Data",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
}
NOT_BUILT = (
    "The pages are not built yet. Run npm ci and npm run build in the folder web, or use Docker."
)


class PageResponse(Response):
    """The data alone for the program in the browser, and a whole page for everything else."""

    def __init__(self, data: dict[str, Any], status: int = 200) -> None:
        super().__init__(status_code=status)
        self.data = data

    async def __call__(self, scope, receive, send) -> None:
        if any(name == DATA_ONLY for name, _ in scope["headers"]):
            made: Response = JSONResponse(self.data, self.status_code, PAGE_HEADERS)
        else:
            made = HTMLResponse(whole(self.data), self.status_code, PAGE_HEADERS)
        made.raw_headers += [one for one in self.raw_headers if one[0] == b"set-cookie"]
        await made(scope, receive, send)


def whole(data: dict[str, Any]) -> str:
    # A "<" could end the element that holds the data.
    held = json.dumps(data).replace("<", "\\u003c")
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>loop</title>\n"
        f"{_loaded()}</head>\n<body>\n"
        f'<script type="application/json" id="page">{held}</script>\n'
        f'<div id="app"></div>\n<noscript>loop needs JavaScript to show its pages.</noscript>\n'
        "</body>\n</html>\n"
    )


def _loaded() -> str:
    """The files that the build made for the first page."""
    try:
        built = json.loads((STATIC / "manifest.json").read_text())["src/main.tsx"]
    except FileNotFoundError:
        return f"<!-- {html.escape(NOT_BUILT)} -->\n"
    styles = "".join(f'<link rel="stylesheet" href="/static/{one}">\n' for one in built["css"])
    return (
        # For browsers that do not show the other one, such as older Safari.
        '<link rel="icon" href="/static/icon-32.png" type="image/png" sizes="32x32">\n'
        '<link rel="icon" href="/static/icon.svg" type="image/svg+xml">\n'
        # Before anything is drawn, so that a dark page does not begin with a white flash.
        '<script src="/static/theme.js"></script>\n'
        f'{styles}<script type="module" src="/static/{built["file"]}"></script>\n'
    )


class Static(StaticFiles):
    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        # The names of those have a hash of what is in them.
        is_named = path.startswith("assets")
        response.headers["Cache-Control"] = f"max-age={31_536_000 if is_named else 300}"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def add(app: FastAPI) -> None:
    app.mount("/static", Static(directory=STATIC, check_dir=False))
