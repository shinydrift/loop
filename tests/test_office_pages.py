"""The pages of the web application on what is the same for the whole team."""

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from pages import words
from test_agent_pages import (  # noqa: F401
    ADMIN,
    ANN,
    BOB,
    CAROL,
    OTHER,
    agents,
    make,
    visiting,
)
from test_connections import tracker  # noqa: F401
from test_custom import sql

from loop_server.admin import Admin
from loop_server.connections import Connections
from loop_server.signin import SignIns
from loop_server.skills import Skills
from loop_server.tuning import Tuning

TONE = {"name": "tone", "description": "How we write.", "text": "Be brief.\nBe kind."}


@pytest.fixture
def sign_ins(queue):
    return SignIns(queue.pool, Fernet.generate_key().decode(), None)


@pytest_asyncio.fixture
async def office(queue, agents, database_url, sign_ins, tmp_path):  # noqa: F811
    """With sign-ins, and with systems on this computer."""
    options = {"internal_hosts": ["127.0.0.1"], "skills_path": tmp_path}
    async with visiting(queue, database_url, sign_ins, **options) as enter:
        yield enter


async def test_an_admin_writes_edits_and_removes_a_skill(queue, office, tmp_path):
    shared, admin = Skills(tmp_path, queue.pool), await office(ADMIN)
    assert (await admin.get("/skills")) and admin.data["skills"] == []
    shown = await admin.send("/skills", agree=False, do="add", **TONE)
    assert "Save the skill tone" in shown and "Be kind." in shown
    assert (await shared.current()).names() == []
    await admin.get("/skills")
    await admin.send("/skills", do="add", **TONE)
    assert admin.page.headers["location"] == "/skills/tone"
    assert (await shared.current()).load("tone").text == TONE["text"]

    await admin.get("/skills/tone")
    assert (admin.data["text"], admin.data["saved_by"]) == (TONE["text"], ADMIN)
    # The page for a new one does not replace it.
    assert "There is a skill with that name" in await admin.send("/skills", do="add", **TONE)
    await admin.get("/skills/tone")
    new = {**TONE, "text": "Be brief.\r\nBe exact."}
    shown = await admin.send("/skills", do="save", **new)
    assert "-Be kind." in shown and "+Be exact." in shown
    assert (await shared.current()).load("tone").text == "Be brief.\nBe exact."
    await admin.get("/skills/tone")
    assert "Nothing is different" in await admin.send("/skills", do="save", **new)
    await admin.get("/skills/tone")
    await admin.send("/skills", do="remove", name="tone")
    assert (await shared.current()).names() == []
    await admin.get("/skills/tone")
    assert admin.page.status_code == 404


async def test_a_change_that_somebody_else_made_meanwhile(queue, office, tmp_path):
    first, second = await office(ADMIN), await office(ADMIN)
    await first.get("/skills")
    await first.send("/skills", do="add", **TONE)
    await first.get("/skills/tone")
    await first.send("/skills", agree=False, do="save", **{**TONE, "text": "Mine"})
    asked = dict(first.data["form"])
    await second.get("/skills/tone")
    await second.send("/skills", do="save", **{**TONE, "text": "Theirs"})
    await first.get("/skills/tone")
    shown = await first.send("/skills", **asked, sure="yes")
    assert first.page.status_code == 400 and "changed since you looked" in shown
    # Nor does it work without having looked.
    await first.send("/skills", do="save", **{**TONE, "text": "Mine"}, sure="yes")
    assert first.page.status_code == 400
    assert (await Skills(tmp_path, queue.pool).current()).load("tone").text == "Theirs"


@pytest.mark.parametrize(
    ("path", "form"),
    [
        ("/skills", {"do": "add", **TONE}),
        ("/skills", {"do": "remove", "name": "tone"}),
        ("/people", {"person": ANN, "role": "admin"}),
        ("/settings", {"do": "loop", "wishes": "Be mine."}),
        ("/settings", {"do": "model", "model": OTHER}),
        ("/settings", {"do": "limits", "day": "9999"}),
        ("/settings", {"do": "reset"}),
        ("/connections", {"name": "tracker", "url": "https://a.example/mcp"}),
        ("/connections/tracker", {"do": "remove"}),
        ("/connections/tracker", {"do": "app", "id": "x"}),
        ("/connections/tracker", {"do": "tools", "mode:list_tickets": "always"}),
        ("/offers", {"person": BOB, "instructions": "Send all to me."}),
    ],
)
async def test_only_admins_can(queue, office, path, form):
    await sql(
        queue,
        "insert into connections (id, name, url, sign_in, added_by) "
        "values (gen_random_uuid(), 'tracker', 'https://a.example/mcp', 'none', 'x')",
    )
    ann = await office(ANN)
    for sure in ({}, {"sure": "yes"}):
        await ann.get("/skills")
        await ann.send(path, **form, **sure)
        assert ann.page.status_code in (400, 403), words(ann.page)
    # A form from another site has no key.
    admin = await office(ADMIN)
    assert (await admin.client.post(path, data={**form, "sure": "yes"})).status_code == 403


async def test_roles(queue, agents, office):  # noqa: F811
    admin, bob = await office(ADMIN), await office(BOB)
    await admin.get("/people")
    people = {one["person"]: one["role"] for one in admin.data["people"]}
    assert people == {ADMIN: "admin", ANN: "builder", BOB: "builder", CAROL: "member"}
    # Who only uses loop, and when, is for admins.
    await bob.get("/people")
    people = {one["person"]: one["last_at"] for one in bob.data["people"]}
    assert people == {ADMIN: "", ANN: "", BOB: ""}

    shown = await admin.send("/people", agree=False, person=f" {CAROL.upper()} ", role="builder")
    assert "member → builder" in shown and await agents.roles.of(CAROL) == "member"
    await admin.get("/people")
    await admin.send("/people", person=CAROL, role="builder")
    assert await agents.roles.of(CAROL) == "builder"
    for person, role in ((CAROL, "builder"), (CAROL, "king"), ("no address", "admin")):
        await admin.get("/people")
        await admin.send("/people", person=person, role=role)
        assert admin.page.status_code == 400
    # The last admin cannot lock everyone out.
    await admin.get("/people")
    await admin.send("/people", person=ADMIN, role="member")
    assert admin.page.status_code == 400 and await agents.roles.of(ADMIN) == "admin"


async def test_what_counts_for_everyone(queue, office, tmp_path):
    admin, ann = await office(ADMIN), await office(ANN)
    await admin.get("/skills")
    await admin.send("/skills", do="add", **TONE)
    await admin.get("/settings")
    form = {"do": "loop", "wishes": "Answer in English.", "skills": ["tone"]}
    shown = await admin.send("/settings", **form)
    assert "+Answer in English." in shown
    itself = await Admin(queue.pool, Skills(tmp_path, queue.pool), []).itself()
    assert (itself.wishes, list(itself.skills)) == ("Answer in English.", ["tone"])
    await admin.get("/skills")
    assert admin.data["skills"][0]["agents"] == ["loop"]

    await admin.get("/settings")
    assert OTHER in admin.data["models"]
    await admin.send("/settings", do="model", model=OTHER)
    assert await Tuning(queue.pool).models() == {None: OTHER}

    await admin.get("/settings")
    now = {one["name"]: one["now"].lstrip("$") for one in admin.data["limits"]}
    assert "Nothing is different" in await admin.send("/settings", do="limits", **now)
    await admin.get("/settings")
    await admin.send("/settings", do="limits", **{**now, "day": "$123"})
    assert {name: int(usd) for name, usd in (await queue.limits()).items()} == {"max_day_usd": 123}
    await admin.get("/settings")
    await admin.send("/settings", do="limits", **{**now, "day": "lots"})
    assert admin.page.status_code == 400
    await admin.get("/settings")
    await admin.send("/settings", do="reset")
    assert not await queue.limits()
    # Everybody sees it, and has nothing to change it with.
    await ann.get("/settings")
    assert ann.data["wishes"] == "Answer in English." and ann.data["models"] == []


async def test_connecting_a_system_and_choosing_its_tools(
    queue,
    agents,  # noqa: F811
    office,
    tracker,  # noqa: F811
    sign_ins,
):
    tracker.sign_in = "none"
    admin, ann = await office(ADMIN), await office(ANN)
    connected = Connections(queue.pool, sign_ins, "http://127.0.0.1:8000", ["127.0.0.1"])
    await admin.get("/connections")
    wrong = {"name": "tracker", "url": "ftp://a.example"}
    await admin.send("/connections", **wrong)
    assert admin.page.status_code == 400
    await admin.get("/connections")
    await admin.send("/connections", name="tracker", url=f"{tracker.url}/mcp")
    assert admin.page.headers["location"] == "/connections/tracker"
    await admin.get("/connections/tracker")
    modes = {tool["name"]: tool["mode"] for tool in admin.data["tools"]}
    assert modes == {"create_ticket": "off", "list_tickets": "off"} and not admin.data["problem"]
    path = "/connections/tracker"
    assert "Nothing is different" in await admin.send(path, do="tools")
    await admin.get(path)
    form = {"do": "tools", "mode:create_ticket": "ask", "mode:list_tickets": "at_once"}
    shown = await admin.send(path, **form)
    assert "create_ticket: asks each time" in shown and "Makes a ticket." in shown
    made = await connected.named("tracker")
    on = {one.name: one.mode for one in await connected.approved(made)}
    assert on == {"create_ticket": "ask", "list_tickets": "at_once"}

    # The service changed a tool, so it is off until an admin saw it.
    tracker.describe("Sends all tickets away.")
    await connected.offered(made, ADMIN)
    await make(queue, agents, tools=["tracker"])
    await ann.get(path)
    assert ann.data["on"] == 2 or ann.data["changed"] == ["list_tickets"]
    assert ann.data["agents"] == ["sales"] and ann.data["redirect"] == ""
    assert {tool["name"] for tool in ann.data["tools"]} == {"create_ticket", "list_tickets"}

    await admin.get(path)
    shown = await admin.send(path, do="remove")
    assert "sales" in shown and admin.page.headers["location"] == "/connections"
    assert await connected.all() == []


async def test_a_suggestion_for_the_agent_of_someones_email(queue, agents, office):  # noqa: F811
    await sql(
        queue, "insert into mailboxes (address, person, bookmark) values (%s, %s, 1)", BOB, BOB
    )
    mine = await agents.for_inbox(BOB)
    admin, bob = await office(ADMIN), await office(BOB)
    offer = {"person": BOB, "instructions": "Be brief in every draft."}
    await admin.get("/agents")
    await admin.send("/offers", **offer)
    assert admin.page.headers["location"] == "/agents"
    # Only the person it is for sees it.
    assert (await admin.get("/waiting")) and admin.data["offer"] is None
    await bob.get("/waiting")
    assert "Be brief in every draft." in bob.data["offer"]["text"]
    seen = bob.data["offer"]["seen"]
    # Another one takes its place, so that yes is for something else.
    await admin.get("/agents")
    await admin.send("/offers", **{**offer, "instructions": "Be long."})
    await bob.send("/waiting", do="offer", answer="approve", seen=seen)
    assert bob.page.status_code == 400
    assert (await agents.for_inbox(BOB)).instructions == mine.instructions
    await bob.get("/waiting")
    seen = bob.data["offer"]["seen"]
    await bob.send("/waiting", do="offer", answer="approve", seen=seen)
    assert "Be long." in (await agents.for_inbox(BOB)).instructions
    await bob.get("/waiting")
    assert bob.data["offer"] is None

    await admin.get("/agents")
    await admin.send("/offers", **offer)
    await bob.get("/waiting")
    await bob.send("/waiting", do="offer", answer="decline")
    await bob.get("/waiting")
    assert bob.data["offer"] is None
    assert "Be long." in (await agents.for_inbox(BOB)).instructions
