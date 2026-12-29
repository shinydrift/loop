"""How the pages of the web application get to a browser."""

import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pages import payload

from loop_server import shell

ODD = "</script><script>alert(1)</script><!-- \u2028 'ü'"


@pytest.fixture
def built(tmp_path, monkeypatch):
    """As the build in web/ leaves it."""
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "main-abc.js").write_text("1")
    (tmp_path / "theme.js").write_text("2")
    entry = {"file": "assets/main-abc.js", "css": ["assets/main-abc.css"]}
    (tmp_path / "manifest.json").write_text(json.dumps({"src/main.tsx": entry}))
    monkeypatch.setattr(shell, "STATIC", tmp_path)
    return tmp_path


def client():
    app = FastAPI()
    shell.add(app)

    @app.get("/page")
    async def page():
        response = shell.PageResponse({"page": "note", "text": ODD}, 404)
        response.set_cookie("visit", "x")
        return response

    return AsyncClient(transport=ASGITransport(app), base_url="http://test")


async def test_the_whole_page_or_its_data_alone(built):
    async with client() as browser:
        page = await browser.get("/page")
        assert page.status_code == 404 and page.headers["content-type"].startswith("text/html")
        assert payload(page) == {"page": "note", "text": ODD}
        assert "alert(1)</script>" not in page.text and "<!--" not in page.text
        for loaded in ("theme.js", "assets/main-abc.js", "assets/main-abc.css"):
            assert f'"/static/{loaded}"' in page.text
        alone = await browser.get("/page", headers={"X-Loop-Data": "1"})
        assert alone.status_code == 404 and alone.json() == {"page": "note", "text": ODD}
        for one in (page, alone):
            assert one.headers["cache-control"] == "no-store"
            # A browser may not show the one that it kept for the other.
            assert one.headers["vary"] == "X-Loop-Data" and "visit=x" in one.headers["set-cookie"]
            policy = one.headers["content-security-policy"]
            assert "script-src 'self';" in policy and "default-src 'none'" in policy


async def test_what_was_built_is_served_and_kept(built):
    async with client() as browser:
        named = await browser.get("/static/assets/main-abc.js")
        assert named.text == "1" and "31536000" in named.headers["cache-control"]
        assert "max-age=300" in (await browser.get("/static/theme.js")).headers["cache-control"]
        for missing in ("nothing.js", "../shell.py", "%2e%2e/shell.py"):
            assert (await browser.get(f"/static/{missing}")).status_code == 404


async def test_without_the_build_the_page_says_so(built):
    (built / "manifest.json").unlink()
    async with client() as browser:
        page = (await browser.get("/page")).text
        assert "npm run build" in page and "main-abc" not in page
