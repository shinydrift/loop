"""The part that fetches packages for the sandbox: what it passes on, and what it refuses."""

import http.client
import importlib.util
import io
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SERVER = Path(__file__).parent.parent / "packages" / "server.py"
FILE = f"packages/ab/cd/{'0' * 60}/a-1.0-py3-none-any.whl"
LIST = f'<a href="https://files.pythonhosted.org/{FILE}#sha256=1">a</a>'


@pytest.fixture
def packages():
    spec = importlib.util.spec_from_file_location("packages_server", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Registry(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.asked.append((self.path, dict(self.headers)))
        if self.path == "/simple/moved/":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/simple/a/")
            self.end_headers()
            return
        if self.path == "/simple/missing/":
            self.send_error(404)
            return
        body = LIST.encode() if self.path.startswith("/simple/") else b"\0data"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@pytest.fixture
def ask(packages, tmp_path, monkeypatch):
    """Sends a request as the sandbox does, with one registry in place of the real ones."""
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    registry = ThreadingHTTPServer(("127.0.0.1", 0), Registry)
    registry.asked = []
    here = f"http://127.0.0.1:{registry.server_port}"
    monkeypatch.setattr(packages, "PLACES", [(p, here) for p, _ in packages.PLACES])
    monkeypatch.setattr(packages, "OPENER", packages.urllib.request.build_opener(packages.Stay))
    path = tmp_path / "p.sock"
    server = packages.Server(path)
    for one in (registry, server):
        threading.Thread(target=one.serve_forever, daemon=True).start()

    def send(path_, method="GET", body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1")
        connection.sock = socket.socket(socket.AF_UNIX)
        connection.sock.connect(str(path))
        connection.request(method, path_, body, headers)
        answer = connection.getresponse()
        return answer.status, answer.read()

    send.asked = registry.asked
    yield send
    for one in (registry, server):
        one.shutdown()
        one.server_close()


def test_which_addresses_are_for_packages(packages):
    for path, address in {
        "/pypi/simple/ruamel.yaml/": "https://pypi.org/simple/ruamel.yaml/",
        f"/pypi/files/{FILE}": f"https://files.pythonhosted.org/{FILE}",
        "/npm/left-pad": "https://registry.npmjs.org/left-pad",
        "/npm/@types%2fnode": "https://registry.npmjs.org/@types%2fnode",
        "/npm/@types/node/-/node-1.0.0.tgz": "https://registry.npmjs.org/@types/node/-/"
        "node-1.0.0.tgz",
    }.items():
        assert packages.place_of(path) == address
    for path in (
        *("/", "", "/pypi/simple/", "/pypi/simple/a", "/pypi/simple/a/?x=1", "/pypi/pypi/a/json"),
        *("/pypi/simple/../", "/pypi/simple/%2e%2e/", "/pypi/files/packages/a.whl"),
        *("/npm/", "/npm/..", "/npm/a/../b", "/npm/-/whoami", "/npm/-/v1/search?text=a"),
        *("/npm/a?write=true", "/npm/a#b", "/npm/a\n", "/npm/a@evil.test", "/npm/a%00"),
        *("http://evil.test/", "//evil.test/", f"/npm/{'a' * 201}"),
    ):
        assert packages.place_of(path) is None, path


def test_only_the_name_of_a_package_gets_out(ask):
    status, body = ask(
        *("/pypi/simple/a/", "GET", b"secret body"),
        **{"X-Secret": "secret", "Cookie": "secret", "User-Agent": "secret", "Accept": "secret"},
    )
    # The files are asked for here as well.
    assert (status, body.decode()) == (200, f'<a href="/pypi/files/{FILE}#sha256=1">a</a>')
    assert ask(f"/pypi/files/{FILE}") == (200, b"\0data")
    assert ask("/npm/a", Accept="application/vnd.npm.install-v1+json; q=1.0, */*")[0] == 200
    assert "secret" not in str(ask.asked) and len(ask.asked) == 3
    assert ask.asked[-1][1]["Accept"] == "application/vnd.npm.install-v1+json"


def test_the_rest_is_refused(ask):
    assert ask("/pypi/simple/")[0] == 403
    for method in ("POST", "PUT", "DELETE", "HEAD", "CONNECT"):
        assert ask("/pypi/simple/a/", method)[0] == 501
    assert not ask.asked
    assert ask("/pypi/simple/missing/")[0] == 404
    # It follows nobody to another place.
    assert ask("/pypi/simple/moved/")[0] == 502
    assert len(ask.asked) == 2


def test_an_address_is_found_wherever_it_is_cut(packages):
    for size in range(65536 - 40, 65536 + 5):
        text = b"x" * size + packages.FILES + b"y" + packages.FILES
        found = b"".join(packages.replaced(io.BytesIO(text), packages.FILES, b"/here/"))
        assert found == b"x" * size + b"/here/y/here/"
