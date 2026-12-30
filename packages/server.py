"""Fetches packages from PyPI and npm for the code in the sandbox, which has no network itself.

Open internet would let code send out what it was given. So this passes on nothing but the name of
a package or of one of its files, in an address that has to look exactly as those of the two
registries do. All else is refused: other places, other methods, and whatever else the code sends,
such as headers and a body.

It serves on a socket in a folder that only the sandboxes share. In there, inside.py makes it look
like a web server on 127.0.0.1, which pip, uv and npm are set to use.
"""

import logging
import os
import re
import shutil
import socketserver
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import BinaryIO

SOCKET = Path("/run/packages/packages.sock")

FILES = b"https://files.pythonhosted.org/"
# What PyPI's lists say instead, so that the files are asked for here as well.
FILES_HERE = b"/pypi/files/"
# Of a package, a version or a file. The start keeps out ".." and the like.
WORD = r"[A-Za-z0-9][A-Za-z0-9._+~-]{0,199}"
NPM_NAME = rf"(?:@{WORD}(?:/|%2[fF]))?{WORD}"
# What may be asked for here, and where that is.
PLACES = [
    (re.compile(rf"/pypi(/simple/{WORD}/)"), "https://pypi.org"),
    (
        re.compile(rf"/pypi/files(/packages/[0-9a-f]{{2}}/[0-9a-f]{{2}}/[0-9a-f]{{60}}/{WORD})"),
        "https://files.pythonhosted.org",
    ),
    (re.compile(rf"/npm(/{NPM_NAME}(?:/-/{WORD}\.tgz)?)"), "https://registry.npmjs.org"),
]
# The forms in which the registries give their lists. The code can only choose one of them.
FORMS = ("application/vnd.pypi.simple.v1+json", "application/vnd.npm.install-v1+json")

ANSWER_SECONDS = 30
# All that one connection may take, longer than any code runs.
CONNECTION_SECONDS = 150
MAX_CONNECTIONS = 48
MAX_BYTES = 500_000_000

log = logging.getLogger("packages")


def place_of(path: str) -> str | None:
    """The address at the registry, or None if this is not for a package."""
    for pattern, host in PLACES:
        if found := pattern.fullmatch(path):
            return host + found[1]
    return None


class Stay(urllib.request.HTTPRedirectHandler):
    """Neither registry sends people elsewhere for packages, so this goes nowhere else."""

    def redirect_request(self, *_) -> None:
        return None


OPENER = urllib.request.build_opener(Stay)


class Handler(BaseHTTPRequestHandler):
    # One request for each connection.
    protocol_version = "HTTP/1.0"
    timeout = ANSWER_SECONDS

    def do_GET(self) -> None:
        address = place_of(self.path)
        if address is None:
            log.warning("refused %.200r", self.path)
            self.send_error(403, "Only packages from PyPI and npm can be fetched here")
            return
        form = next((form for form in FORMS if form in self.headers.get("Accept", "")), "*/*")
        headers = {"Accept": form, "Accept-Encoding": "identity", "User-Agent": "loop-packages"}
        try:
            with OPENER.open(
                urllib.request.Request(address, headers=headers), timeout=ANSWER_SECONDS
            ) as answer:
                self._pass_on(answer, is_list=self.path.startswith("/pypi/simple/"))
            log.info("fetched %s", address)
        except urllib.error.HTTPError as error:
            error.close()
            log.info("%s for %s", error.code, address)
            self.send_error(404 if error.code in (404, 410) else 502)
        except (BrokenPipeError, ConnectionResetError):
            pass  # The code ended, or did not want the rest.
        except OSError as error:
            log.warning("could not fetch %s: %s", address, error)
            # Too late if a part is sent already. Then it is cut off, which pip and npm notice.
            if not self.sent:
                self.send_error(502, "The registry cannot be reached")

    sent = False

    def _pass_on(self, answer, is_list: bool) -> None:
        length = answer.headers.get("Content-Length")
        if length and int(length) > MAX_BYTES:
            self.send_error(413)
            return
        self.sent = True
        self.send_response(200)
        self.send_header("Content-Type", answer.headers.get("Content-Type", "text/plain"))
        if length and not is_list:
            self.send_header("Content-Length", length)
        self.end_headers()
        if is_list:
            for piece in replaced(answer, FILES, FILES_HERE):
                self.wfile.write(piece)
        else:
            shutil.copyfileobj(answer, self.wfile, 65536)

    def log_message(self, *_) -> None:
        pass  # What matters is logged above.


def replaced(source: BinaryIO, old: bytes, new: bytes) -> Iterator[bytes]:
    """The source with one text in place of another, without holding all of it: some are long."""
    rest = b""
    while chunk := source.read(65536):
        rest = (rest + chunk).replace(old, new)
        # The text can begin here and end in the next chunk.
        yield rest[: -len(old)]
        rest = rest[-len(old) :]
    yield rest


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, path: Path):
        self.free = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(str(path), Handler)

    def process_request(self, request, client_address) -> None:
        # The rest waits its turn, as code can open more than there is memory for.
        self.free.acquire()
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        # Else code that reads very slowly could keep others from their packages.
        end = threading.Timer(CONNECTION_SECONDS, _cut, [request])
        end.daemon = True
        end.start()
        try:
            super().process_request_thread(request, client_address)
        finally:
            end.cancel()
            self.free.release()

    def handle_error(self, request, client_address) -> None:
        log.info("a connection was cut off")


def _cut(connection) -> None:
    try:
        connection.shutdown(2)
    except OSError:
        pass


def main() -> None:
    SOCKET.unlink(missing_ok=True)
    os.umask(0)  # The sandboxes run as another user. Only they share this folder.
    with Server(SOCKET) as server:
        log.info("ready")
        server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    main()
