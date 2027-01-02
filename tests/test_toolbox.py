"""One set of rules for all tools: those that loop brings, GitHub's and those of other systems."""

import pytest
import pytest_asyncio
from scripted import ScriptedModel
from test_agent_pages import ADMIN, ANN, agents, make  # noqa: F401
from test_api import client  # noqa: F401
from test_connections import ADA, Teller, tracker  # noqa: F401
from test_custom import ask, sql
from test_knowledge import known  # noqa: F401
from test_loom import loom, using  # noqa: F401
from test_manage_api import call  # noqa: F401
from test_office_pages import office  # noqa: F401
from test_personal import (  # noqa: F401
    ALICE,
    ISSUES,
    LIST_ISSUES,
    asked,
    github,
    in_slack,
    mcp,
    sign_ins,
)
from test_personal import make_worker as personal_worker
from test_worker import finish, serving

from loop_server.agents import CustomBuilder, build_agents, build_itself
from loop_server.connection_admin import ConnectionAdmin
from loop_server.connections import Connections, kept
from loop_server.custom import CustomAgents, Person, Refused
from loop_server.db import migrate
from loop_server.guard import Access
from loop_server.loom import make_loom
from loop_server.toolbox import NAMES, SETS, Toolbox, access, mode_of
from loop_server.worker import Worker

TIME = {"timezone": "Asia/Kolkata"}


@pytest_asyncio.fixture
async def switch(queue):
    """As an admin who approves what they are shown. Returns that."""
    agents = CustomAgents(queue.pool)  # noqa: F811
    await agents.roles.give(ADA, "admin", "test")
    admin = ConnectionAdmin(Connections(queue.pool), agents)

    async def switch(name, person=ADA, **modes):
        by, args = Person(person), {"name": name, **modes}
        if problem := await admin.refusal(by, "switch_connection_tools", args):
            raise Refused(problem)
        shown = await admin.preview(by, "switch_connection_tools", args)
        await admin.change(by, "switch_connection_tools", args, shown)
        return shown["text"]

    return switch


def make_worker(queue, settings, model):
    built = build_agents(model, queue)

    async def itself(_):
        return build_itself(model, queue, modes=await Toolbox(queue.pool).modes())

    build = CustomBuilder(model, queue).build
    return Worker(queue, built["assistant"], settings, built, build, build_itself=itself)


async def make_agent(queue, tools, person=ALICE):
    agents = CustomAgents(queue.pool)  # noqa: F811
    await agents.roles.give(person, "builder", "test")
    job = {"name": "helper", "instructions": "x", "tools": tools}
    made = await agents.save(await ask(queue, person), job)
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    return made


def test_who_is_asked_before_a_tool_is_used():
    chosen = {
        "remember": "always",
        "run_python": "ask",
        "loom_get_order": "at_once",
        "run_bash": "off",
    }
    for tool, is_own, trusted, modes, expected in (
        # As it was before admins could change it.
        ("current_time", False, (), {}, Access.ALLOW),
        ("search_documents", False, (), {}, Access.ALLOW),
        ("remember", True, (), {}, Access.CAREFUL),
        ("remember", False, (), {}, Access.ASK),
        ("loom_get_order", True, (), {}, Access.ALLOW),
        ("loom_get_order", False, (), {}, Access.ASK),
        ("loom_get_order", False, ("Loom",), {}, Access.ALLOW),
        ("change_upgrade_tier", True, ("Loom",), {}, Access.ASK),
        ("add_knowledge", True, (), {}, Access.ASK),
        # And as an admin wants it.
        ("remember", True, (), chosen, Access.ALLOW),
        ("remember", False, (), chosen, Access.ASK),
        ("run_python", True, (), chosen, Access.ASK),
        ("run_bash", True, (), chosen, None),
        ("loom_get_order", False, ("Loom",), chosen, Access.CAREFUL),
    ):
        assert access(tool, is_own, trusted, modes) is expected, (tool, is_own, modes)
    # Whatever the database says.
    assert mode_of("change_upgrade_tier", {"change_upgrade_tier": "always"}) == "ask"
    # Else a setting could reach loop's own "change_agent" and "change_loop".
    assert not [name for name in NAMES if name.startswith("change_")]


async def test_a_setting_holds_for_agents_and_for_loop_itself(queue, settings, switch):
    settings = settings.model_copy(update={"max_day_usd": 50})
    model = ScriptedModel(steps=["current_time"], args=TIME, offered=[])
    made = await make_agent(queue, ["current_time"])
    async with serving(make_worker(queue, settings, model)):
        for agent in (made.key, "assistant"):
            await switch("current_time", always=["current_time"])
            run = await in_slack(queue, ALICE, "time?", agent=agent)
            await finish(queue, run)
            assert await queue.list_actions(run.id) == []

            shown = await switch("current_time", ask=["current_time"])
            assert "asks each time (it was: always runs at once)" in shown
            assert "Agents that have it: helper" in shown
            for _ in range(2):  # One yes is for one use.
                run = await in_slack(queue, ALICE, "time?", agent=agent)
                action = await asked(queue, run)
                assert action.tool == "current_time"
                await queue.decide(run.id, action.id, approve=True)
                [run] = await finish(queue, run)
                assert run.status == "succeeded"

            await switch("current_time", off=["current_time"])
            model.offered.clear()
            await finish(queue, await in_slack(queue, ALICE, "time?", agent=agent))
            assert model.offered and "current_time" not in model.offered


async def test_what_cannot_be_switched(switch):
    for name, modes, person, reason in (
        ("current_time", {"off": ["current_time"]}, ALICE, "Only an admin"),
        ("knowledge", {"always": ["add_knowledge"]}, ADA, "asks each time"),
        ("run_python", {"ask": ["rm"]}, ADA, "has no tool rm"),
        ("run_python", {}, ADA, "Name the tools"),
    ):
        with pytest.raises(Refused, match=reason):
            await switch(name, person, **modes)
    assert "Careful" in await switch("remember", always=["remember"])
    assert "off (it was: asks each time)" in await switch("knowledge", off=["add_knowledge"])


async def test_removing_what_came_with_loop(queue, switch):
    admin = ConnectionAdmin(Connections(queue.pool), CustomAgents(queue.pool))
    for name in ("github", "loom"):
        problem = await admin.refusal(Person(ADA), "remove_connection", {"name": name})
        assert ("switch off" if name == "github" else "switched off instead") in problem


async def test_an_agent_gets_a_single_tool(queue, settings):
    with pytest.raises(Refused, match="No such tool: documents:nope, run_python:rm"):
        await make_agent(queue, ["run_python:rm", "documents:nope"])
    made = await make_agent(queue, ["run_python:run_bash", "github:list_issues"])
    model = ScriptedModel(offered=[])
    build = CustomBuilder(model, queue, sandbox_folder="/nowhere").build
    built = build_agents(model, queue)
    async with serving(Worker(queue, built["assistant"], settings, built, build)):
        await finish(queue, await in_slack(queue, ALICE, "hi", agent=made.key))
    assert {"run_bash", LIST_ISSUES} <= set(model.offered)
    assert not [one for one in model.offered if one in ("run_python", "give_files")]
    assert [one for one in model.offered if one.startswith("github__")] == [LIST_ISSUES]


async def test_single_tools_of_loom(queue, settings, loom, switch):  # noqa: F811
    business = make_loom(using(settings, loom))
    read = business.reads[0].name
    agents = CustomAgents(queue.pool, loom=business)  # noqa: F811
    await agents.roles.give(ALICE, "builder", "test")
    job = {"name": "sales", "instructions": "x"}
    with pytest.raises(Refused, match="No such tool: loom:nope"):
        await agents.save(await ask(queue), {**job, "tools": ["loom:nope"]})
    made = await agents.save(await ask(queue), {**job, "tools": [f"loom:{read}"]})
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    await agents.toolbox.switch("loom", {read: "ask"}, ADA)
    model = ScriptedModel(steps=[f"loom_{read}"], args={"key": "7"}, offered=[])
    built = build_agents(model, queue, business=business)
    build = CustomBuilder(model, queue, business=business).build
    async with serving(Worker(queue, built["assistant"], settings, built, build)):
        run = await in_slack(queue, ALICE, "look", agent=made.key)
        action = await asked(queue, run)
        await queue.decide(run.id, action.id, approve=True)
        await finish(queue, run)
    assert [one for one in model.offered if one.startswith("loom_")] == [f"loom_{read}"]
    # That yes was for one use, so it is not taken for one that lasts.
    assert "Loom" not in await agents.trusted_with(made.key, ALICE)


async def test_github_comes_with_loop_once(queue, database_url):
    connected = Connections(queue.pool)
    there = await connected.named("github")
    on = await connected.approved(there)
    assert len(on) == 9 and {(one.mode, one.set_by) for one in on} == {("always", "loop")}
    assert there.url == "https://api.githubcopilot.com/mcp/"
    await connected.switch(there, {"list_issues": None}, ADA)
    await migrate(database_url)
    assert len(await connected.approved(there)) == 8


async def test_a_new_wording_at_github(
    queue,
    settings,
    sign_ins,  # noqa: F811
    mcp,  # noqa: F811
):
    """What came with loop goes on. What an admin read is off until they read it again."""
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    model = ScriptedModel(steps=[LIST_ISSUES], args=ISSUES)
    connected = Connections(queue.pool, sign_ins, internal=["127.0.0.1"])
    async with serving(personal_worker(queue, settings, sign_ins, model)):
        await finish(queue, await in_slack(queue, ALICE, "issues?"))
        assert len(mcp) == 1
        there = await connected.named("github")
        now = (await connected.offered(there, ALICE, "alices"))["list_issues"]
        new = {"tool": kept(now), "mode": "always"}
        await connected.switch(there, {"list_issues": new}, ADA)
        await finish(queue, await in_slack(queue, ALICE, "issues?"))
        assert len(mcp) == 2
        old = {**new, "tool": {**new["tool"], "description": "Something else."}}
        await connected.switch(there, {"list_issues": old}, ADA)
        await finish(queue, await in_slack(queue, ALICE, "issues?"))
        assert len(mcp) == 2


async def test_a_yes_from_before_github_was_a_connection(queue):
    made = await make_agent(queue, ["github"])
    run = await queue.enqueue("x", requested_by="bob@acme.test", agent=made.key)
    action = await queue.propose_action(run.id, "c1", "list_issues", {})
    await sql(queue, "update actions set status = 'done' where id = %s", action.id)
    trusted = await CustomAgents(queue.pool).trusted_with(made.key, "bob@acme.test")
    assert {LIST_ISSUES, "github__search_code"} <= trusted


async def test_the_pages_have_one_list(queue, agents, office):  # noqa: F811
    await make(queue, agents, tools=["github", "run_python:run_bash"])
    admin, ann = await office(ADMIN), await office(ANN)
    await ann.get("/connections")
    listed = [one["name"] for one in ann.data["connections"]]
    assert listed == ["github", *SETS]
    assert ann.data["connections"][0]["agents"] == ["sales"]

    await ann.get("/agents/sales")
    picks = {one["name"]: one for one in ann.data["tools"]}
    assert {name for name, one in picks.items() if one["is_on"]} == {
        "github",
        "run_python:run_bash",
    }
    assert picks["github"]["title"] == "All of GitHub" and picks["github"]["group"] == "GitHub"
    assert picks["github:list_issues"]["title"] == "List issues"
    assert picks["knowledge"]["rule"] == picks["loom_changes"]["rule"] == "Asks each time"

    path = "/connections/run_python"
    await admin.get(path)
    assert [one["value"] for one in admin.data["modes"]] == ["off", "ask", "at_once", "always"]
    tools = {one["name"]: one for one in admin.data["tools"]}
    change = {"do": "tool", "tool": "run_bash", "mode": "ask"}
    await admin.send(path, **change, seen=tools["run_bash"]["seen"])
    assert admin.page.status_code == 303
    await ann.get("/agents/sales")
    rules = {one["name"]: one["rule"] for one in ann.data["tools"]}
    assert rules["run_python:run_bash"] == "Asks each time"
    assert rules["run_python"] == "Depends on the tool"
    await admin.get("/connections/knowledge")
    assert [one["value"] for one in admin.data["modes"]] == ["off", "ask"]


async def test_the_api_has_the_same_names(call):  # noqa: F811
    listed = {one["name"]: one for one in await call(ANN, "GET", "/connections")}
    assert listed["github"]["sign_in"] == "github" and listed["loom"]["sign_in"] == "built_in"
    path = "/connections/remember"
    now = await call(ADMIN, "PATCH", f"{path}/tools", tools={"remember": "ask"})
    assert now["tools"][0]["mode"] == "ask"
    await call(ANN, "PATCH", f"{path}/tools", 403, tools={"remember": "off"})
    await call(
        ADMIN, "PATCH", "/connections/knowledge/tools", 400, tools={"add_knowledge": "always"}
    )
    await call(ADMIN, "DELETE", path, 400)
