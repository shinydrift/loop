"""Files that come with a message in Slack or an email, until the agent has them."""

import base64
import struct

import aiohttp
import pytest
from scripted import ScriptedModel
from test_custom import for_email, sql
from test_email import make_worker as with_email
from test_gmail import CLIENT, encode, fake  # noqa: F401
from test_sandbox import local_sandbox
from test_slack import runs, said_by, slack  # noqa: F401
from test_worker import finish, serving

from loop_server import received, slack_files
from loop_server.agents import CustomBuilder, build_agents
from loop_server.config import GmailClientSettings
from loop_server.email import EmailWatcher
from loop_server.gmail import Gmail
from loop_server.pictures import unfit
from loop_server.received import NotFetched, Sent, Wanted, fetch_all, place, plain_name
from loop_server.retention import delete_old
from loop_server.worker import Worker

BINARY = b"PK\x03\x04\xff\0"
PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 10, 20) + b"\xff"


def in_slack(fake, name, data, **more):  # noqa: F811
    """A file as Slack describes it, which it then gives out."""
    fake.files[name] = data
    url = f"{fake.url}/files/{name}"
    return {"id": f"F{name}", "name": name, "size": len(data), "url_private": url, **more}


def make_worker(queue, settings, model, folder):
    agents = build_agents(model, queue, sandbox_folder=folder)
    build = CustomBuilder(model, queue, sandbox_folder=folder).build
    return Worker(queue, agents["assistant"], settings, agents, build)


async def said(slack, *where):  # noqa: F811
    """Without the invisible spaces that keep names of files from becoming links."""
    return [text.replace("\u200b", "") for text in await slack.said(*where)]


async def outputs(queue):
    query = (
        "select coalesce(detail->>'result', detail->>'error') as text from run_events "
        "where kind in ('tool_finished', 'tool_failed') order by id"
    )
    return [row["text"] for row in await (await sql(queue, query)).fetchall()]


@pytest.fixture
def slack_hosts(slack, monkeypatch):  # noqa: F811
    monkeypatch.setattr(slack_files, "HOSTS", (slack.url,))


async def test_an_agent_gets_what_people_attach_in_slack(
    queue,
    settings,
    slack,  # noqa: F811
    slack_hosts,
    tmp_path,
):
    model = ScriptedModel(
        steps=["run_bash", "read_file"],
        args_of={
            "run_bash": {"command": "ls received; wc -c < 'received/a b.xlsx'"},
            "read_file": {"file_path": "/received/note.txt"},
        },
    )
    files = [in_slack(slack, "a b.xlsx", BINARY), in_slack(slack, "note.txt", b"buy milk")]
    async with (
        local_sandbox(tmp_path) as folder,
        serving(make_worker(queue, settings, model, folder)),
    ):
        # Without any text.
        await slack.event("UALICE", "", ts="1.0", files=files, subtype="file_share")
        [answer] = await said(slack, "D1")
        # The next one of the same name takes nothing away.
        again = [in_slack(slack, "note.txt", b"buy bread")]
        await slack.event("UALICE", "and this", ts="2.0", thread_ts="1.0", files=again)
        _, second = await said(slack, "D1", 2)
    assert "[Attached: a b.xlsx, note.txt]" in answer
    assert '"/received/a b.xlsx" (6 bytes), "/received/note.txt" (8 bytes)' in answer
    listed, read, more, _ = await outputs(queue)
    assert listed == "a b.xlsx\nnote.txt\n6" and "buy milk" in read
    assert '"/received/note-2.txt" (9 bytes)' in second and "note-2.txt" in more
    # What is shown to people is what was written, and it counts as text of others.
    first, _ = await runs(queue)
    assert first["message"].endswith("[Attached: a b.xlsx, note.txt]")
    row = await (await sql(queue, "select outside_text from runs order by seq limit 1")).fetchone()
    assert row["outside_text"]
    await sql(queue, "update runs set finished_at = now() - interval '40 days'")
    await delete_old(queue.pool, 30)
    assert not await (await sql(queue, "select 1 from sent_files")).fetchall()


async def test_files_from_the_thread_come_along(
    queue,
    settings,
    slack,  # noqa: F811
    slack_hosts,
    tmp_path,
):
    slack.thread = [
        said_by("UBOB", "the numbers", "10.0", files=[in_slack(slack, "q3.csv", b"x\n1\n")]),
        said_by("UALICE", "<@UBOT> sum it up", "11.0", thread_ts="10.0"),
    ]
    async with serving(make_worker(queue, settings, ScriptedModel(), str(tmp_path))):
        await slack.event("UALICE", "<@UBOT> sum it up", "C1", ts="11.0", thread_ts="10.0")
        [answer] = await said(slack, "C1")
    assert "[Attached: q3.csv]" in answer and '"/received/q3.csv"' in answer


async def test_what_slack_does_not_give_out_is_said(slack, slack_hosts, monkeypatch):  # noqa: F811
    client = slack.app.client
    fine = in_slack(slack, "a.txt", b"a")
    elsewhere = {**fine, "url_private": "https://files.slack.com.evil.test/a.txt"}
    slack.files["login.pdf"] = None  # Slack shows its page to sign in.
    found = await fetch_all(
        slack_files.wanted(
            client,
            [
                fine,
                {**fine, "file_access": "check_file_info"},
                elsewhere,
                {**fine, "mode": "external"},
                {**fine, "mode": "tombstone"},
                {**fine, "url_private": f"{slack.url}/files/login.pdf"},
                {**fine, "size": received.MAX_BYTES + 1},
            ],
        )
    )
    assert [one.data for one in found[:3]] == [b"a", b"a", None]
    said = [one.problem for one in found[2:]]
    for words, problem in zip(
        ("where it is", "outside Slack", "deleted", "files:read", "too large"), said, strict=True
    ):
        assert words in problem
    # The token goes to Slack alone.
    assert slack.file_tokens == {"Bearer xoxb-test"}


async def test_a_file_brings_the_sandbox_but_not_where_strangers_start_an_agent(queue, tmp_path):
    agent = await for_email(queue, "me@example.com")
    build = CustomBuilder(ScriptedModel(), queue, sandbox_folder=str(tmp_path)).build
    for watches, has in ((True, False), (False, True)):
        await sql(queue, "update custom_agent_versions set watches_inbox = %s", watches)
        for with_files in (False, True):
            built = await build(agent.key, "me@example.com", with_files=with_files)
            tools = built.graph.get_graph().nodes["tools"].data.tools_by_name
            assert ("run_python" in tools) == (has and with_files)


async def test_an_agent_gets_the_attachments_of_an_email(queue, settings, fake):  # noqa: F811
    await for_email(queue, fake.address)
    model = ScriptedModel(
        steps=["read_file", "read_file", "write_draft"],
        args_of={
            "read_file": {"file_path": "/received/a.txt"},
            "write_draft": {"body": "Thank you."},
        },
    )
    async with aiohttp.ClientSession() as session:
        gmail = Gmail(
            session, GmailClientSettings(**CLIENT), "refresh", fake.url, f"{fake.url}/token"
        )
        await gmail.connect()
        watcher = EmailWatcher(queue, gmail)
        await watcher.take_new()
        fake.add("Our order")
        parts = fake.messages[-1]["payload"]["parts"]
        logo = [{"name": "Content-ID", "value": "<logo>"}]
        for name, kind, data, headers in (
            ("order.pdf", "application/pdf", BINARY, []),
            ("logo.png", "image/png", PNG, logo),
            ("gone.pdf", "application/pdf", None, []),
        ):
            fake.attached[name] = data
            body = {"attachmentId": name, "size": len(data or b"x")}
            parts.append({"mimeType": kind, "filename": name, "body": body, "headers": headers})
        assert await watcher.take_new()
        async with serving(with_email(queue, settings, model)):
            [row] = await (await sql(queue, "select run_id from emails")).fetchall()
            [run] = await finish(queue, await queue.get(row["run_id"]))
    assert run.status == "succeeded", run.error
    assert '"attachments": [\n  "a.txt",\n  "order.pdf",\n  "gone.pdf"\n ]' in run.message
    # The agent has no tools but these, and can read a file with them.
    assert "FILE" in (await outputs(queue))[0]
    assert '"/received/order.pdf" (6 bytes)' in run.output
    assert '"gone.pdf": Gmail did not give it out' in run.output and "logo" not in run.output


async def test_no_more_than_fits_is_fetched(monkeypatch):
    monkeypatch.setattr(received, "MAX_BYTES", 10)
    monkeypatch.setattr(received, "MAX_FILES", 5)

    def one(size, data):
        async def fetch(most):
            if isinstance(data, Exception):
                raise data
            return data

        return Wanted("a", size, fetch)

    wanted = [one(6, b"x" * 6), one(5, b"never"), one(0, b"x" * 5), one(1, TimeoutError())]
    found = await fetch_all([*wanted, one(4, b"x" * 4), one(0, b"")])
    assert [one.data for one in found] == [b"x" * 6, None, None, None, b"x" * 4, None]
    problems = [one.problem for one in found if one.data is None]
    assert ["too large" in p for p in problems] == [True, True, False, False]
    assert "just now" in problems[2] and "one too many" in problems[3]
    with pytest.raises(NotFetched):
        raise NotFetched


def test_names_lead_nowhere_else():
    for name, plain in {
        "../../etc/passwd": "_.._etc_passwd",
        "a\nb.txt": "a_b.txt",
        "...": "file",
        "\u202egnp.exe": "_gnp.exe",
        "x" * 200 + ".pdf": "x" * 96 + ".pdf",
    }.items():
        assert plain_name(name) == plain
        files, _ = place([Sent(plain, b"")], ())
        assert list(files) == [f"/received/{plain}"]


def test_a_picture_that_would_break_the_conversation_is_not_shown():
    jpeg = b"\xff\xd8\xff\xe0\0\x04ab\xff\xc0\0\x11\x08" + struct.pack(">HH", 9000, 10) + b"\0" * 9
    pages = b"%PDF-1.4 " + b"/Type /Page " * 101
    fits = {"a.png": PNG, "a.JPG": jpeg.replace(b"\x23\x28", b"\0\x09"), "a.pdf": b"%PDF-1.4"}
    fits |= {"a.docx": BINARY, "a.gif": b"GIF89a"}
    for name, data in fits.items():
        assert unfit(name, data) is None, name
    for name, data, why in (
        ("a.png", b"<html>", "not a picture"),
        ("a.jpg", PNG, "not a picture"),
        ("a.jpg", jpeg, "too large"),
        ("a.png", PNG + b"\0" * 4_000_000, "too large"),
        ("a.heic", BINARY, "JPEG"),
        ("a.pdf", BINARY, "not a PDF"),
        ("a.pdf", b"%PDF-1.4 /Encrypt 1 0 R", "password"),
        ("a.pdf", pages, "too long"),
    ):
        assert why in unfit(name, data), name


async def test_the_model_sees_pictures_and_pdfs_as_they_are(
    queue,
    settings,
    slack,  # noqa: F811
    slack_hosts,
    tmp_path,
):
    pdf = b"%PDF-1.4 all of it is text"
    files = [in_slack(slack, "a.pdf", pdf), in_slack(slack, "b.png", b"no picture")]
    seen = []

    class Looks(ScriptedModel):
        def _generate(self, messages, *args, **kwargs):
            seen[:] = [m.content for m in messages if m.type == "tool"]
            return super()._generate(messages, *args, **kwargs)

    model = Looks(steps=["read_file"], args={"file_path": "/received/a.pdf"})
    async with serving(make_worker(queue, settings, model, str(tmp_path))):
        await slack.event("UALICE", "look", ts="1.0", files=files, subtype="file_share")
        await slack.said("D1")
        [[block]] = seen
        assert base64.b64decode(block["base64"]) == pdf
        model.args["file_path"] = "/received/b.png"
        await slack.event("UALICE", "and the other", ts="2.0", thread_ts="1.0")
        await slack.said("D1", 2)
    assert "is not a picture of the type" in str(seen[-1])
