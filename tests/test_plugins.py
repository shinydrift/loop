"""Plugins: what can be in one, and installing, finishing, updating and removing them."""

import asyncio
import json
from importlib.resources import files as files_of

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from test_agent_pages import ADMIN, ANN, agents, visiting  # noqa: F401
from test_asking import Teller
from test_connections import tracker  # noqa: F401
from test_custom import sql
from test_knowledge import known  # noqa: F401
from test_manage_api import call  # noqa: F401
from test_slack import slack  # noqa: F401
from test_whole_skills import zipped
from test_worker import serving

from loop_server.admin import Admin
from loop_server.agents import CustomBuilder, build_agents
from loop_server.connection_admin import ConnectionAdmin
from loop_server.connections import Connections
from loop_server.custom import CustomAgents, Person, Refused
from loop_server.guard import NotPossible
from loop_server.plugin_admin import PluginAdmin, describe
from loop_server.plugins import BadPlugin, Plugins, pack, read_plugin, shipped, unpack
from loop_server.signin import GITHUB, GMAIL, SignInFailed, SignIns
from loop_server.skills import Skills, bundled
from loop_server.slack import make_app, make_client
from loop_server.worker import Worker

BY = Person(ADMIN)
SKILL = "---\nname: tone\ndescription: How we write.\n---\n\nBe kind.\n"
EXTRA = """
title: Ticket help
connections:
  tracker:
    links_to: tracker.example
    tools: {list_tickets: at_once}
questions:
  - {key: shop, ask: "What is the shop called?"}
agents:
  - name: helper
    instructions: "Help {{shop}} with tickets."
    tools: ["tracker:list_tickets"]
    skills: [tone]
"""


def files(url, extra=EXTRA, version="1", **others):
    about = {"name": "ticket-help", "version": version, "description": "Looks after tickets."}
    servers = {"mcpServers": {"tracker": {"type": "http", "url": url}}}
    found = {
        ".claude-plugin/plugin.json": json.dumps(about).encode(),
        ".mcp.json": json.dumps(servers).encode(),
        "skills/tone/SKILL.md": SKILL.encode(),
        "loop.yaml": extra.encode(),
        **others,
    }
    return {path: data for path, data in found.items() if data}


@pytest.fixture
def sign_ins(queue):
    # Whether a service is set up is all that counts here.
    return SignIns(queue.pool, Fernet.generate_key().decode(), None, gmail=object())


@pytest.fixture
def plugging(queue, agents, sign_ins, tmp_path):  # noqa: F811
    shared = Skills(tmp_path, queue.pool)
    its = CustomAgents(queue.pool, shared)
    connections = Connections(queue.pool, sign_ins, internal=["127.0.0.1"])
    return PluginAdmin(Admin(queue.pool, shared), ConnectionAdmin(connections, its), its)


@pytest.fixture
def do(plugging):
    """Looks at a change, and then makes it. Returns both texts."""

    async def do(change, name="ticket-help", by=BY, **args):
        args = {"name": name, **args}
        if problem := await plugging.refusal(by, f"{change}_plugin", args):
            raise Refused(problem)
        shown = await plugging.preview(by, f"{change}_plugin", args)
        return shown["text"], await plugging.change(by, f"{change}_plugin", args, shown)

    return do


@pytest_asyncio.fixture
async def upload(plugging, tracker):  # noqa: F811
    async def upload(**changes):
        found = files(f"{tracker.url}/mcp", **changes)
        await plugging.plugins.upload(read_plugin(found), ADMIN)

    return upload


# What can be in one


def test_those_that_come_with_loop():
    there = shipped()
    assert set(there) == {"outlook", "gmail", "exa", "github", "uber-eats-seller"}
    assert (there["outlook"].mail, there["gmail"].mail) == ("outlook", "gmail")
    shown = describe(there["exa"], {})
    assert "https://mcp.exa.ai/mcp" in shown and "web_search_exa: runs at once" in shown
    assert there["exa"].agents[0].without_notes


def test_what_loop_does_not_use_is_named():
    servers = {"tracker": {"url": "https://a.example/mcp"}, "local": {"command": "run-me"}}
    servers["keyed"] = {"url": "https://b.example/mcp", "headers": {"X": "${KEY}"}}
    others = {".mcp.json": json.dumps(servers).encode(), "hooks/hooks.json": b"{}"}
    plugin = read_plugin({f"folder/{path}": data for path, data in files("x", **others).items()})
    assert list(plugin.connections) == ["tracker"]
    shown = describe(plugin, {"shop": "Ada's"})
    for part in ("the program local", "the connection keyed", "hooks", "Help Ada's with"):
        assert part in shown


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({".claude-plugin/plugin.json": b""}, "not a plugin"),
        ({".claude-plugin/plugin.json": b"[]"}, "cannot be read"),
        ({".claude-plugin/plugin.json": b'{"name": "../x"}'}, "lower-case"),
        ({"loop.yaml": b"mial: gmail"}, "mial"),
        ({"loop.yaml": b"connections: {other: {}}"}, "not a connection"),
        ({"skills/tone/SKILL.md": b"Be kind."}, "header"),
        ({"loop.yaml": EXTRA.replace("key: shop", "key: name").encode()}, "no question asks"),
        ({"loop.yaml": EXTRA.replace('"tracker:list', '"tracker:drop').encode()}, "not allow"),
    ],
)
def test_what_cannot_be_a_plugin(changes, reason):
    with pytest.raises(BadPlugin, match=reason):
        read_plugin(files("https://a.example/mcp", **changes))


def test_an_answer_cannot_fill_another_gap():
    extra = EXTRA.replace("Help {{shop}}", "Help {{shop}} in {{city}}").replace(
        "questions:", 'questions:\n  - {key: city, ask: "Where?"}'
    )
    plugin = read_plugin(files("https://a.example/mcp", extra=extra))
    made = plugin.filled(plugin.agents[0], {"shop": "{{city}}", "city": "Oslo"})
    assert made["instructions"] == "Help {{city}} in Oslo with tickets."


# Installing


async def test_install_then_sign_in_then_finish(plugging, upload, do, tracker, sign_ins):  # noqa: F811
    tracker.sign_in = "key"
    await upload()
    with pytest.raises(Refused, match="What is the shop called"):
        await do("install")
    shown, said = await do("install", answers={"shop": "Ada's"})
    for part in (tracker.url, "list_tickets: runs at once", "Be kind.", "Help Ada's with"):
        assert part in shown
    assert 'connect tracker"' in said and "switch on list_tickets" in said
    connection = await plugging.connections.named("tracker")
    # Nothing can be used before an admin has read what the service says about it.
    assert await plugging.connections.approved(connection) == []
    assert await plugging.agents.named("helper") is None
    with pytest.raises(NotPossible, match="not connected"):
        await do("finish")

    tracker.good.add("its-key")
    await sign_ins.save(ADMIN, "", {"access_token": "its-key"}, connection.service)
    shown, said = await do("finish")
    assert "Lists tickets." in shown and "New agent helper" in shown
    assert said == "Done. Everything is ready."
    [tool] = await plugging.connections.approved(connection)
    assert (tool.name, tool.mode, tool.set_by) == ("list_tickets", "at_once", ADMIN)
    made = await plugging.agents.named("helper")
    assert (made.instructions, made.owner) == ("Help Ada's with tickets.", ADMIN)
    assert (made.tools, made.skills) == (["tracker:list_tickets"], ["tone"])
    with pytest.raises(NotPossible, match="Nothing is left"):
        await do("finish")
    # What an admin switches off later, or removes, does not come back as a step.
    await plugging.connections.switch(connection, {"list_tickets": None}, ADMIN)
    await plugging.agents.remove(BY, "helper")
    assert await plugging.steps(ADMIN, (await plugging.plugins.installed())["ticket-help"]) == []


async def test_only_admins_and_only_what_they_saw(plugging, upload, do, tracker):  # noqa: F811
    tracker.sign_in = "none"
    await upload()
    answers = {"shop": "Ada's"}
    with pytest.raises(Refused, match="Only an admin"):
        await do("install", by=Person(ANN), answers=answers)
    args = {"name": "ticket-help", "answers": answers}
    shown = await plugging.preview(BY, "install_plugin", args)
    await upload(version="2")
    with pytest.raises(Refused, match="changed since"):
        await plugging.change(BY, "install_plugin", args, shown)
    assert await plugging.connections.named("tracker") is None
    with pytest.raises(Refused, match="comes with loop"):
        found = {**files("x"), ".claude-plugin/plugin.json": b'{"name": "gmail"}'}
        await plugging.plugins.upload(read_plugin(found), ADMIN)


async def test_what_is_there_already_stays(plugging, upload, do, tracker):  # noqa: F811
    tracker.sign_in = "none"
    await upload()
    there = await plugging.connections.add("tracker", f"{tracker.url}/mcp", None, ADMIN)
    await plugging.agents.save(BY, {"name": "helper", "instructions": "Mine."})
    shown, _ = await do("install", answers={"shop": "Ada's"})
    assert "connection tracker is there already" in shown and "called helper is there" in shown
    await do("finish")
    assert (await plugging.agents.named("helper")).instructions == "Mine."
    shown, _ = await do("remove", keep_agents=False)
    assert "tracker" not in shown and "helper" not in shown
    assert await plugging.connections.named("tracker") == there
    assert await plugging.agents.named("helper")
    assert "tone" not in (await plugging.admin.shared.current()).names()


async def test_nothing_is_left_of_one_that_failed(plugging, upload, do, tracker):  # noqa: F811
    tracker.sign_in = "none"
    servers = {"tracker": {"url": f"{tracker.url}/mcp"}, "gone": {"url": f"{tracker.url}/nothing"}}
    await upload(**{".mcp.json": json.dumps(servers).encode()})
    with pytest.raises(Refused, match="no MCP server"):
        await do("install", answers={"shop": "Ada's"})
    assert await plugging.connections.named("tracker") is None
    assert "ticket-help" not in await plugging.plugins.installed()
    other = {"skills/tone/SKILL.md": SKILL.replace("kind", "rude").encode()}
    await plugging.admin.upload(
        BY, read_plugin(files("https://a.example/mcp", **other)).skills["tone"], "none"
    )
    await upload()
    with pytest.raises(Refused, match="another skill called tone"):
        await do("install", answers={"shop": "Ada's"})


# Later on


async def test_an_update_keeps_what_was_changed_here(plugging, upload, do, tracker):  # noqa: F811
    tracker.sign_in = "none"
    await upload()
    await do("install", answers={"shop": "Ada's"})
    await do("finish")
    with pytest.raises(Refused, match="no other version"):
        await do("update")
    new = EXTRA.replace("with tickets", "with all tickets")
    await upload(version="2", extra=new)
    shown, said = await do("update")
    assert "+> Help Ada's with all tickets." in shown or "with all tickets" in shown
    assert "-Version: 1" in shown and "+Version: 2" in shown and "Be kind" not in shown
    assert said == "Updated. Everything is ready."
    made = await plugging.agents.named("helper")
    assert made.instructions == "Help Ada's with all tickets."

    args = {"name": "helper", "instructions": "Ours.", "tools": made.tools, "skills": made.skills}
    await plugging.agents.save(BY, args)
    both = new.replace("list_tickets: at_once", "list_tickets: at_once, create_ticket: ask")
    both = both.replace('list_tickets"]', 'list_tickets", "tracker:create_ticket"]')
    await upload(version="3", extra=both)
    shown, said = await do("update")
    assert "helper was changed here" in shown and "create_ticket" in said
    await do("finish")
    connection = await plugging.connections.named("tracker")
    on = {one.name: one.mode for one in await plugging.connections.approved(connection)}
    assert on == {"list_tickets": "at_once", "create_ticket": "ask"}
    assert (await plugging.agents.named("helper")).instructions == "Ours."
    # A tool that the new version does without goes off.
    await upload(version="4", extra=new)
    await do("update")
    assert [one.name for one in await plugging.connections.approved(connection)] == ["list_tickets"]


async def test_an_agent_that_works_for_someone_else_is_left_alone(
    queue,
    plugging,
    upload,
    do,
    tracker,  # noqa: F811
):
    tracker.sign_in = "none"
    await upload()
    await do("install", answers={"shop": "Ada's"})
    await do("finish")
    await sql(
        queue,
        "update custom_agent_versions set saved_by = %s, cron = '0 9 * * *'",
        ANN,
    )
    await upload(version="2", extra=EXTRA.replace("with tickets", "with all tickets"))
    shown, _ = await do("update")
    assert f"helper works by itself for {ANN}" in shown
    made = await plugging.agents.named("helper")
    assert (made.saved_by, made.instructions) == (ANN, "Help Ada's with tickets.")


async def test_remove_with_its_agents(plugging, upload, do, tracker):  # noqa: F811
    tracker.sign_in = "none"
    await upload()
    await do("install", answers={"shop": "Ada's"})
    await do("finish")
    shown, _ = await do("remove", keep_agents=False)
    assert "Agents that have it: helper" in shown and "The agent helper goes" in shown
    assert await plugging.agents.named("helper") is None
    assert await plugging.connections.named("tracker") is None
    # It can be installed again.
    await do("install", answers={"shop": "Bob's"})


async def test_a_mail_service_is_there_while_its_plugin_is(queue, plugging, do, sign_ins):
    # From before there were plugins.
    await sign_ins.save(ANN, ANN, {"refresh_token": "x"}, GMAIL)
    shown, _ = await do("remove", GMAIL)
    assert "sign-ins for it are deleted" in shown.replace("\n", " ")
    assert await sign_ins.inboxes() == {} and GMAIL not in await sign_ins.mail_on()
    with pytest.raises(SignInFailed, match="install the gmail plugin"):
        await sign_ins.start_link(ANN)
    _, said = await do("install", GMAIL)
    assert said == "Installed. Everything is ready." and GMAIL in await sign_ins.mail_on()
    await do("remove", "outlook")
    with pytest.raises(Refused, match="not set up on this server"):
        await do("install", "outlook")


# GitHub, and the practice seller


async def test_github_is_there_while_its_plugin_is(queue, plugging, do, sign_ins):
    sign_ins.github = object()
    await sign_ins.save(ANN, "ann", {"access_token": "x"}, GITHUB)
    before = await plugging.connections.approved(await plugging.connections.named(GITHUB))
    shown, _ = await do("remove", GITHUB)
    assert "Nobody can connect GitHub any more" in shown
    assert not await sign_ins.github_on() and await sign_ins.connected(GITHUB) == {}
    sign_ins.github = None
    with pytest.raises(Refused, match="Your own GitHub access"):
        await do("install", GITHUB)
    sign_ins.github = object()
    args = {"name": GITHUB, "url": "https://a.example/mcp"}
    assert "taken" in await plugging.connecting.refusal(BY, "add_connection", args)
    shown, said = await do("install", GITHUB)
    assert "only if you name repositories" in shown and said == "Installed. Everything is ready."
    now = await plugging.connections.approved(await plugging.connections.named(GITHUB))
    assert await sign_ins.github_on() and [one.name for one in now] == [one.name for one in before]


async def test_summaries_go_to_the_channel_where_they_are_added(plugging, do, sign_ins):
    sign_ins.github, in_channel = object(), Person(ADMIN, "C1")
    await do("remove", GITHUB)
    with pytest.raises(Refused, match="owner/name"):
        await do("install", GITHUB, answers={"repositories": "shop"})
    repositories = {"repositories": "Acme/Shop, acme/till"}
    shown, said = await do("install", GITHUB, answers=repositories)
    assert "new pull requests in acme/shop, acme/till" in shown
    assert '"connect github"' in said and "in the channel" in said
    with pytest.raises(NotPossible, match="only be added in Slack"):
        await do("finish", GITHUB)
    with pytest.raises(NotPossible, match="pull-requests"):
        await do("finish", GITHUB, by=in_channel)
    await sign_ins.save(ADMIN, "ada", {"access_token": "x"}, GITHUB)
    shown, said = await do("finish", GITHUB, by=in_channel)
    assert "New agent pull-requests" in shown and said == "Done. Everything is ready."
    made = await plugging.agents.named("pull-requests")
    assert (made.watches, made.channel) == (["acme/shop", "acme/till"], "C1")
    assert "at most 120 words" in made.instructions

    # Other answers can be given later, also where there is no channel.
    with pytest.raises(Refused, match="no other version"):
        await do("update", GITHUB, answers=repositories)
    _, said = await do("update", GITHUB, answers={"repositories": "acme/web"})
    made = await plugging.agents.named("pull-requests")
    assert said == "Updated. Everything is ready."
    assert (made.watches, made.channel) == (["acme/web"], "C1")
    shown, _ = await do("update", GITHUB, answers={"repositories": ""})
    assert "pull-requests stays as it is" in shown


async def test_who_uses_github_has_its_plugin_already(queue, plugging, sign_ins):
    """What the migration does, on a server from before."""
    script = (files_of("loop_server") / "migrations/053_github_plugin.sql").read_text()
    state = (
        "select exists (select 1 from plugins where name = 'github') as plugin, "
        "exists (select 1 from connections where sign_in = 'github' and removed_at is null) as it"
    )

    async def migrated():
        async with queue.pool.connection() as conn:
            await conn.execute("delete from plugins where name = 'github'")
            await conn.execute(script, prepare=False)
            return tuple((await (await conn.execute(state)).fetchone()).values())

    await sign_ins.save(ANN, "ann", {"access_token": "x"}, GITHUB)
    assert await migrated() == (True, True)
    await sql(queue, "delete from sign_ins")
    assert await migrated() == (False, False)
    await sql(queue, "update connections set removed_at = null")
    args = {"name": "reader", "instructions": "Read.", "tools": ["github"]}
    await plugging.agents.save(BY, args)
    assert await migrated() == (True, True)


async def test_the_seller(plugging, do):
    name = "uber-eats-seller"
    assert name not in (await plugging.admin.shared.current()).names()
    await do("install", name)
    made = await plugging.agents.named("seller")
    assert (made.skills, made.without_notes) == ([name], True)
    assert (await plugging.admin.shared.current()).load(name).text
    await do("remove", name, keep_agents=False)
    assert name not in (await plugging.admin.shared.current()).names()


async def test_who_had_the_seller_before_keeps_it(queue, tmp_path, do):
    name = "uber-eats-seller"
    had = Skills(tmp_path, queue.pool, had=[name, "other"])
    now = await had.current()
    assert now.names() == [name] and now.load(name).text and name in bundled()
    # The plugin takes over from there, and takes it along when it goes.
    await do("install", name)
    assert (await had.current()).by_admin(name)
    # An agent that has it also counts, whatever the settings say.
    await sql(queue, "delete from skill_versions")
    assert (await Skills(tmp_path, queue.pool).current()).names() == [name]


# In the web application and the API


async def test_the_pages(queue, agents, database_url, sign_ins, tracker, tmp_path):  # noqa: F811
    tracker.sign_in = "none"
    options = {"internal_hosts": ["127.0.0.1"], "skills_path": tmp_path}
    async with visiting(queue, database_url, sign_ins, **options) as enter:
        admin, ann = await enter(ADMIN), await enter(ANN)
        await Plugins(queue.pool).upload(read_plugin(files(f"{tracker.url}/mcp")), ADMIN)
        assert "Ticket help" in await admin.get("/plugins")
        shown = await admin.get("/plugins/ticket-help")
        assert "What is the shop called?" in shown and "Be kind." in shown
        form = {"do": "install", "answer_shop": "Ada's"}
        assert "Help Ada's" in await admin.send("/plugins/ticket-help", **form)
        assert admin.page.headers["location"] == "/plugins/ticket-help"
        await admin.get("/plugins/ticket-help")
        assert [one["kind"] for one in admin.data["steps"]] == ["finish"]
        await ann.get("/plugins/ticket-help")
        await ann.send("/plugins/ticket-help", do="finish")
        assert ann.page.status_code == 400
        assert "Lists tickets." in await admin.send("/plugins/ticket-help", do="finish")
        await admin.get("/plugins/ticket-help")
        assert admin.data["steps"] == [] and admin.data["has_agents"]
        await admin.send("/plugins/ticket-help", do="remove", agents="keep")
        assert admin.page.headers["location"] == "/plugins"
        await admin.get("/plugins/ticket-help")
        await admin.send("/plugins/ticket-help", do="drop")
        await admin.get("/plugins/ticket-help")
        assert admin.page.status_code == 404


async def test_repositories_can_be_named_later(queue, agents, database_url, sign_ins):  # noqa: F811
    sign_ins.github = object()
    async with visiting(queue, database_url, sign_ins) as enter:
        admin = await enter(ADMIN)
        await admin.get("/plugins/github")
        [question] = admin.data["questions"]
        assert question["optional"] and admin.data["steps"] == []
        form = {"do": "update", "answer_repositories": "acme/shop"}
        assert "acme/shop" in await admin.send("/plugins/github", **form)
        await admin.get("/plugins/github")
        assert [one["kind"] for one in admin.data["steps"]] == ["account", "channel"]
        assert admin.data["questions"] == []


async def test_the_api(call, tracker):  # noqa: F811
    tracker.sign_in = "none"
    data = zipped(files(f"{tracker.url}/mcp"))
    await call(ANN, "POST", "/plugins", 403, raw=data)
    made = await call(ADMIN, "POST", "/plugins", 201, raw=data)
    assert (made["added_by"], made["installed_by"]) == (ADMIN, "")
    path = "/plugins/ticket-help"
    await call(ADMIN, "POST", f"{path}/install", 400, answers={})
    made = await call(ADMIN, "POST", f"{path}/install", answers={"shop": "Ada's"})
    assert made["steps"] and made["installed_by"] == ADMIN
    assert (await call(ADMIN, "POST", f"{path}/finish"))["steps"] == []
    assert (await call(ANN, "GET", "/agents/helper"))["name"] == "helper"
    await call(ADMIN, "POST", f"{path}/remove?keep_agents=false", 204)
    await call(ADMIN, "DELETE", path, 204)
    await call(ADMIN, "GET", path, 404)


def test_the_zip_keeps_hidden_files():
    plugin = shipped()["exa"]
    assert unpack(pack(plugin.files)).hash == plugin.hash


# In Slack


async def test_loop_offers_and_installs_one(queue, settings, plugging, upload, tracker):  # noqa: F811
    tracker.sign_in = "none"
    await upload()
    settings = settings.model_copy(update={"max_day_usd": 500, "max_person_day_usd": 500})
    parts = {"shared": plugging.admin.shared, "connected": plugging.connections}

    async def tell(person, tool, **args):
        model = Teller(steps=[tool], args=args, seen=[])
        built = build_agents(model, queue, **parts)
        builder = CustomBuilder(model, queue, **parts)
        worker = Worker(queue, built["assistant"], settings, built, builder.build)
        shown = ""
        async with serving(worker):
            run = await queue.enqueue("do it", requested_by=person)
            while (now := await queue.get(run.id)).status not in ("succeeded", "failed"):
                for action in await queue.list_actions(run.id):
                    if action.status == "pending":
                        shown = action.preview["text"]
                        await queue.decide(run.id, action.id, True, decided_by=person)
                await asyncio.sleep(0.02)
        assert now.status == "succeeded", now.error
        return shown, now.output

    _, listed = await tell(ANN, "list_plugins")
    assert "- exa (not installed): Web research with Exa." in listed
    # Nobody has read yet what somebody uploaded.
    assert f"ticket-help (not installed): uploaded by {ADMIN}" in listed
    _, shown = await tell(ANN, "show_plugin", name="ticket-help")
    assert "Ask first, for shop: What is the shop called?" in shown
    args = {"name": "ticket-help", "answers": {"shop": "Ada's"}}
    shown, said = await tell(ANN, "install_plugin", **args)
    assert shown == "" and "Only an admin" in said
    shown, said = await tell(ADMIN, "install_plugin", **args)
    assert "Help Ada's with" in shown and "1. Finish the plugin" in said
    shown, said = await tell(ADMIN, "finish_plugin", name="ticket-help")
    assert "Lists tickets." in shown and said == "Done. Everything is ready."
    assert await plugging.agents.named("helper")
    shown, said = await tell(ADMIN, "remove_plugin", name="ticket-help", keep_agents=True)
    assert "agent helper stays" in shown and said == "Removed."


async def test_connecting_an_inbox_without_its_plugin(queue, slack, sign_ins, do):  # noqa: F811
    await do("remove", GMAIL)
    slack.app = make_app(queue, make_client("xoxb-1", f"{slack.url}/"), "T1", sign_ins)
    await slack.event("UALICE", "connect gmail", "D1")
    assert "install the gmail plugin" in (await slack.said("D1"))[0]
