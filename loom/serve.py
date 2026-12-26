"""Starts Loom, next to the key that it checks loop's tokens with.

Loom fetches that key only over https or from its own computer. So it is served here, to this
container alone, from a file that loop writes.

With --apply, it first makes or updates the tables that the ontology describes.
"""

import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from loom.cli import main

KEYS = Path("/run/loom-public/jwks.json")


class Keys(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        # Read each time, so that a new key works without a restart.
        body = KEYS.read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", 8930), Keys)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    *options, ontology = sys.argv[1:]
    if "--apply" in options and (problem := main(["apply", ontology, "--yes"])):
        sys.exit(problem)
    sys.exit(main(["serve", ontology]))
