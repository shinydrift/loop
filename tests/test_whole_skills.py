"""Skills with other files: scripts, pictures and all else that agentskills.io allows."""

import io
import zipfile

import pytest
from scripted import ScriptedModel
from test_custom import ask, sql
from test_sandbox import local_sandbox
from test_skills import ALICE, agents, folder, make_worker, results, save, say, shared  # noqa: F401
from test_worker import serving

from loop_server.admin import Admin
from loop_server.agents import CustomBuilder, build_agents
from loop_server.custom import CustomAgents, Person, Refused
from loop_server.skills import BadSkill, Header, Skills, as_file, package, parse, unzip
from loop_server.worker import Worker

LOGO = b"\x89PNG\0\xff"
MAIN = "---\nname: pdf\ndescription: x\n---\nGo."


def zipped(files, link=None):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
        if link:
            info = zipfile.ZipInfo(link)
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "/etc/passwd")
    return data.getvalue()


async def test_an_agent_reads_the_files_of_its_skills(
    queue,
    settings,
    agents,  # noqa: F811
    shared,  # noqa: F811
    folder,  # noqa: F811
    tmp_path,
):
    (tmp_path / "secret").write_text("the key")
    (folder / "updates" / "scripts").mkdir()
    (folder / "updates" / "scripts" / "count.py").write_text("print(42)")
    (folder / "updates" / ".hidden").write_text("no")
    (folder / "updates" / "form.docx").write_bytes(LOGO)
    (folder / "updates" / "link.txt").symlink_to(tmp_path / "secret")
    (folder / "updates" / "all").symlink_to(tmp_path)
    made = await save(queue, agents)
    model = ScriptedModel(
        steps=["open_skill", "read_file", "ls", "grep", "write_file"],
        args={"name": "updates"},
        args_of={
            "read_file": {"file_path": "/skills/updates/scripts/count.py"},
            "ls": {"path": "/skills/updates"},
            "grep": {"pattern": "print", "path": "/"},
            "write_file": {"file_path": "/skills/updates/scripts/count.py", "content": "x"},
        },
    )
    async with serving(make_worker(queue, settings, model, shared)):
        await say(queue, made.key)
        opened, read, listed, found = await results(queue)
        failed = "select detail->>'result' as text from run_events where kind = 'tool_failed'"
        [refused] = await (await sql(queue, failed)).fetchall()
        model.steps[:] = ["read_file"]
        model.args_of["read_file"] = {"file_path": "/skills/updates/form.docx"}
        await say(queue, made.key)
        [_, binary] = await (await sql(queue, failed)).fetchall()
    assert "Its files are in /skills/updates" in opened
    assert "form.docx, scripts/count.py" in opened
    assert "Left out" in opened and "link.txt" in opened
    assert "hidden" not in opened and "secret" not in opened
    assert "print(42)" in read and "/skills/updates/scripts/count.py" in found
    assert "SKILL.md" in listed and "form.docx" in listed and "link" not in listed
    assert "cannot be changed" in refused["text"] and "not text" in binary["text"]
    # The sandbox is not there, so no agent is told about it.
    assert "run_bash" not in model.offered


async def test_a_skill_with_scripts_brings_the_sandbox(
    queue,
    settings,
    agents,  # noqa: F811
    shared,  # noqa: F811
    folder,  # noqa: F811
    tmp_path,
):
    (folder / "updates" / "scripts").mkdir()
    (folder / "updates" / "scripts" / "count.sh").write_text("#!/bin/bash\nwc -c < $1 > size\n")
    text = "---\nname: refunds\ndescription: x\n---\nAsk Ann."
    (folder / "refunds" / "SKILL.md").write_text(text)
    made = await save(queue, agents)
    plain = await save(queue, agents, name="plain", skills=["refunds"])
    script = "$SANDBOX_SKILLS/updates/scripts/count.sh"
    model = ScriptedModel(
        steps=["open_skill", "write_file", "run_bash", "read_file"],
        args={"name": "updates"},
        args_of={
            "write_file": {"file_path": "/in.txt", "content": "four"},
            "run_bash": {"command": f"{script} in.txt; ls $SANDBOX_SKILLS"},
            "read_file": {"file_path": "/size"},
        },
    )
    async with local_sandbox(tmp_path) as sockets:
        build = CustomBuilder(model, queue, None, sockets, shared=shared).build
        built = build_agents(model, queue)
        async with serving(Worker(queue, built["assistant"], settings, built, build)):
            await say(queue, made.key)
            assert {"run_bash", "run_python"} <= set(model.offered)
            *_, ran, read = await results(queue)
            assert ran.startswith("updates\nSaved: /size\n") and "4" in read
            model.steps.clear()
            await say(queue, plain.key)
            assert not {"run_bash", "run_python"} & set(model.offered)
        # Where strangers start the agent, only an admin gives it tools.
        await sql(queue, "update custom_agent_versions set watches_inbox = true")
        email = (await build(made.key, ALICE)).graph
        names = email.get_graph().nodes["tools"].data.tools_by_name
        assert "open_skill" in names and "run_bash" not in names


def test_all_that_the_header_can_say(folder, shared):  # noqa: F811
    text = """---
name: updates
description: >
  How to write
  updates.
license: Apache-2.0
compatibility: Needs jq
metadata:
  author: acme
  version: 1.0
allowed-tools: Bash(git add:*) Bash(jq:*) Read
hooks: {something: else}
---
Go."""
    (folder / "updates" / "SKILL.md").write_text(text)
    skill = shared.load("updates")
    assert skill.description == "How to write updates." and skill.brings_code
    assert skill.header == Header(
        *("Apache-2.0", "Needs jq", {"author": "acme", "version": "1.0"}),
        ["Bash(git add:*)", "Bash(jq:*)", "Read"],
    )
    # What an agent finds in the sandbox says the same.
    assert parse(as_file(skill)) == ("updates", skill.description, "Go.", skill.header)
    (folder / "updates" / "SKILL.md").write_text(text.replace("Needs jq", "x" * 501))
    assert "compatibility" in shared.problem("updates")


def test_a_zip_file_becomes_a_skill():
    files = {
        "pdf-main/SKILL.md": MAIN,
        "pdf-main/a/logo.png": LOGO,
        "pdf-main/.git/config": "x",
        "__MACOSX/pdf-main/SKILL.md": "x",
        "README.md": "outside of it",
        "pdf-main/examples/SKILL.md": "of an example",
    }
    found = package(unzip(zipped(files)))
    assert (found.name, found.text) == ("pdf", "Go.")
    assert found.files == {"a/logo.png": LOGO, "examples/SKILL.md": b"of an example"}


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"a.txt": "x"}, "no SKILL.md"),
        ({"a/SKILL.md": MAIN, "b/SKILL.md": MAIN}, "more than one"),
        ({"SKILL.md": MAIN, "../up": "x"}, "cannot be called"),
        ({"SKILL.md": MAIN, "a/../../up": "x"}, "cannot be called"),
        ({"SKILL.md": MAIN, "a//b": "x"}, "cannot be called"),
        ({"SKILL.md": MAIN, "a": "x", "a/b": "x"}, "also a file"),
        ({"SKILL.md": MAIN, "big": b"0" * 10_000_001}, "10 MB"),
        ({"SKILL.md": MAIN, "bomb": b"0" * 100_000_000}, "10 MB"),
        ({"SKILL.md": MAIN, **{str(i): "" for i in range(301)}}, "300 files"),
        ({"SKILL.md": MAIN.replace("pdf", "../x")}, "lower-case"),
    ],
)
def test_what_cannot_be_uploaded(files, reason):
    with pytest.raises(BadSkill, match=reason):
        package(unzip(zipped(files)))


def test_zip_files_that_play_tricks():
    with pytest.raises(BadSkill, match="cannot be read"):
        unzip(b"nonsense")
    with pytest.raises(BadSkill, match="is a link"):
        unzip(zipped({"SKILL.md": MAIN}, link="passwords"))


async def test_files_of_a_skill_stay_with_its_text(queue, folder):  # noqa: F811
    """Uploads, edits of the text and changes to files each make a version."""
    await CustomAgents(queue.pool).roles.give(ALICE, "admin", "test")
    shared, by = Skills(folder, queue.pool), Person(ALICE)  # noqa: F811
    admin = Admin(queue.pool, shared)
    main = MAIN.replace("---\nGo", "license: MIT\n---\nGo").encode()
    found = package({"SKILL.md": main, "logo.png": LOGO, "scripts/a.py": b"print(1)"})
    with pytest.raises(Refused, match="Only an admin"):
        await admin.upload(Person("bob@acme.test"), found, "none")
    await admin.upload(by, found, "none")
    with pytest.raises(Refused, match="There is a skill with that name"):
        await admin.upload(by, found, "none")

    async def files(name):
        now = await shared.current()
        return await now.contents(now.load(name))

    seen = await admin.seen("pdf")
    new = {"name": "pdf", "description": "y", "text": "Go on."}
    await admin.save(by, "save_skill", new, seen)
    assert await files("pdf") == {"logo.png": LOGO, "scripts/a.py": b"print(1)"}
    assert (await shared.current()).load("pdf").header.license == "MIT"

    # As loop does it when somebody asks in Slack.
    run = await ask(queue, ALICE)
    more = {**new, "files": {"scripts/a.py": None, "scripts/b.sh": "echo hi"}}
    shown = await admin.preview(run, "save_skill", more)
    assert "The file scripts/a.py goes" in shown["text"] and "echo hi" in shown["text"]
    assert "Its other files stay: logo.png" in shown["text"]
    await admin.save(run, "save_skill", more, shown["version"])
    assert await files("pdf") == {"logo.png": LOGO, "scripts/b.sh": b"echo hi"}
    for bad, reason in (
        ({"../x": "x"}, "cannot be called"),
        ({"x": "x" * 20_000}, "characters together"),
    ):
        assert reason in await admin.refusal(run, "save_skill", {**new, "files": bad})
    with pytest.raises(Refused, match="It has no file nope"):
        await admin.change_files(by, "pdf", {"nope": None})
    with pytest.raises(Refused, match="was changed since"):
        await admin.change_files(by, "pdf", {"a": b"x"}, seen)

    # One in the server's folder keeps its files there, until somebody changes them here.
    (folder / "refunds" / "form.pdf").write_bytes(LOGO)
    assert (await shared.current()).load("refunds").folder
    await admin.change_files(by, "refunds", {"b.txt": b"x"})
    assert await files("refunds") == {"form.pdf": LOGO, "b.txt": b"x"}
    now = (await shared.current()).load("refunds")
    assert now.text == "Ask Ann first." and not now.folder
