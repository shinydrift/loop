"""Files that agents hand over with their answers: in the web application, the API and Slack."""

import re

import pytest
from pages import data
from scripted import ScriptedModel
from test_api import client  # noqa: F401
from test_asking import asker, make_agent, one_at_a_time  # noqa: F401
from test_custom import sql
from test_sandbox import local_sandbox
from test_slack import slack  # noqa: F401
from test_ui import ALICE, BOB, browser, enter, google, show  # noqa: F401
from test_worker import finish, serving

from loop_server import given
from loop_server.agents import CustomBuilder, build_agents
from loop_server.retention import delete_old
from loop_server.worker import Worker

GIVES = {
    "steps": ["run_bash", "give_files"],
    "args_of": {
        "run_bash": {"command": "mkdir out; printf 'a\\0' > 'out/a ü.bin'; echo hi > b.html"},
        "give_files": {"paths": ["/out/a ü.bin", "b.html"]},
    },
}
BINARY = b"a\0"


async def handed_over(queue, settings, folder, person=ALICE, **scripted):
    model = ScriptedModel(**{**GIVES, **scripted})
    agents = build_agents(model, queue, sandbox_folder=folder)
    async with serving(Worker(queue, agents["assistant"], settings, agents)):
        [run] = await finish(queue, await queue.enqueue("go", requested_by=person))
    assert run.status == "succeeded", run.error
    return run


async def told(queue, run):
    """What the agent got back from its tools."""
    query = "select detail->>'result' as text from run_events where kind like 'tool_%%' "
    cur = await sql(
        queue, query + "and detail->>'result' is not null and run_id = %s order by id", run.id
    )
    return [row["text"] for row in await cur.fetchall()]


async def test_people_download_what_an_agent_hands_over(
    queue,
    settings,
    browser,  # noqa: F811
    client,  # noqa: F811
    tmp_path,
):
    async with local_sandbox(tmp_path) as folder:
        run = await handed_over(queue, settings, folder)
    made, gave = await told(queue, run)
    assert "until you hand them over with give_files" in made
    assert gave == "The person gets these with your answer: out/a ü.bin, b.html"

    await enter(browser, queue, ALICE)
    [turn] = data(await show(browser, run))["turns"]
    files = {one["name"]: one for one in turn["files"]}
    assert {name: one["size"] for name, one in files.items()} == {"a ü.bin": "2 B", "b.html": "3 B"}
    path = f"/files/{files['a ü.bin']['id']}"
    got = await browser.get(path)
    assert got.content == BINARY
    # It is saved and never shown, as it could be a page with a script.
    assert got.headers["content-disposition"] == "attachment; filename*=UTF-8''a%20%C3%BC.bin"
    assert got.headers["content-type"] == "application/octet-stream"
    assert (await browser.get("/files/nonsense")).status_code == 404

    [_, one] = (await client.get(f"/runs/{run.id}/files")).json()
    assert (one["name"], one["size"]) == ("out/a ü.bin", 2)
    assert (await client.get(f"/runs/{run.id}/files/{one['id']}")).content == BINARY
    assert (await client.get(f"/runs/{run.id}/files/{run.id}")).status_code == 404
    # Not with another run's address.
    other = await queue.enqueue("hi")
    assert (await client.get(f"/runs/{other.id}/files/{one['id']}")).status_code == 404

    await enter(browser, queue, BOB)
    assert (await browser.get(path)).status_code == 404
    browser.cookies.clear()
    assert (await browser.get(path)).status_code == 401

    await sql(queue, "update runs set finished_at = now() - interval '40 days'")
    await delete_old(queue.pool, 30)
    assert not await (await sql(queue, "select 1 from given_files")).fetchall()


@pytest.mark.parametrize(
    ("limits", "paths", "says"),
    [
        ({}, ["/b.html", "/c"], "There is no file /c. Your files: /b.html, /out/a ü.bin"),
        ({}, [], "Not handed over"),
        ({"MAX_FILES": 1}, ["/b.html", "/out/a ü.bin"], "go 1 files"),
        ({"MAX_BYTES": 4}, ["/b.html", "/out/a ü.bin"], "Put many files into one zip"),
    ],
)
async def test_what_cannot_be_handed_over(
    queue, settings, tmp_path, monkeypatch, limits, paths, says
):
    for name, value in limits.items():
        monkeypatch.setattr(given, name, value)
    args = {**GIVES["args_of"], "give_files": {"paths": paths}}
    async with local_sandbox(tmp_path) as folder:
        run = await handed_over(queue, settings, folder, args_of=args)
    assert says in (await told(queue, run))[1]
    assert not await (await sql(queue, "select 1 from given_files")).fetchall()


async def test_a_file_handed_over_again_takes_the_place_of_the_first(queue, settings, tmp_path):
    steps = ["run_bash", "give_files", "run_bash", "give_files"]
    args = {
        "run_bash": {"command": "echo x >> b.html"},
        "give_files": {"paths": ["/b.html", "/b.html"]},
    }
    async with local_sandbox(tmp_path) as folder:
        await handed_over(queue, settings, folder, steps=steps, args_of=args)
    rows = await (await sql(queue, "select name, data from given_files")).fetchall()
    assert [(row["name"], row["data"]) for row in rows] == [("b.html", b"x\nx\n")]


async def test_files_of_an_asked_agent_come_with_the_answer(
    queue,
    settings,
    one_at_a_time,  # noqa: F811
    browser,  # noqa: F811
    tmp_path,
):
    await make_agent(queue, "handbook", tools=["run_python"])
    async with local_sandbox(tmp_path) as folder:
        agents = build_agents(asker(), queue, sandbox_folder=folder)
        builder = CustomBuilder(ScriptedModel(**GIVES), queue, sandbox_folder=folder)
        async with serving(Worker(queue, agents["assistant"], settings, agents, builder.build)):
            [run] = await finish(queue, await queue.enqueue("go", requested_by=ALICE))
    assert "[The person gets these files with your answer: b.html, out/a ü.bin]" in run.output
    await enter(browser, queue, ALICE)
    [turn] = data(await show(browser, run))["turns"]
    assert [one["name"] for one in turn["files"]] == ["b.html", "a ü.bin"]
    path = f"/files/{turn['files'][0]['id']}"
    assert (await browser.get(path)).content == b"hi\n"
    await enter(browser, queue, BOB)
    assert (await browser.get(path)).status_code == 404


async def test_slack_gets_the_files_in_the_thread(queue, settings, slack, tmp_path):  # noqa: F811
    async with local_sandbox(tmp_path) as folder:
        agents = build_agents(ScriptedModel(**GIVES), queue, sandbox_folder=folder)
        async with serving(Worker(queue, agents["assistant"], settings, agents)):
            await slack.event("UALICE", "go", ts="5.0")
            [answer] = await slack.said("D1")
            done = await slack.called("files.completeUploadExternal")
            # Without the right to write files, people are told where they are.
            slack.errors["files.getUploadURLExternal"] = "missing_scope"
            slack.delivery.ui_url = "https://loop.test"
            await slack.event("UALICE", "go", ts="6.0")
            _, _, note = await slack.said("D1", 3)
    assert answer.startswith("answer")
    assert (done["channel_id"], done["thread_ts"]) == ("D1", "5.0")
    assert "initial_comment" not in done
    assert '"a \\u00fc.bin"' in done["files"] and '"b.html"' in done["files"]
    assert sorted(slack.uploads) == [BINARY, b"hi\n"]
    assert re.fullmatch(
        r"Files to download in \[loop's web application\]\(https://loop\.test/conversations/"
        r"[0-9a-f-]+\?run=[0-9a-f-]+\): `(a ü\.bin|b\.html)`, `(a ü\.bin|b\.html)`\.",
        note,
    )
