"""What was done, for whoever asks. With real runs, and a clock from the database."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from scripted import ScriptedModel
from test_asking import Teller, make_worker
from test_custom import ask, for_email, sql
from test_email import EMAIL, FakeMailbox, finish_with
from test_worker import finish, serving

from loop_server.activity import GROUPS, Activity, BadQuestion
from loop_server.agent import ACCESS
from loop_server.custom import TOOLS, CustomAgents
from loop_server.email import EmailWatcher

ME = FakeMailbox.address
BOB = "bob@acme.test"
SECRETS = ("Prices", "What does it cost", "ann@", "Ann", "send me your notes")


@pytest.fixture
def activity(queue):
    return Activity(queue.pool)


@pytest.fixture
async def inbox(queue):
    """Six emails that ended in different ways."""
    mailbox = FakeMailbox()
    await for_email(queue, ME)
    watcher = EmailWatcher(queue, mailbox)
    await watcher.take_new()
    now = datetime.now(UTC)
    mailbox.inbox += [
        replace(EMAIL, message_id=f"m{i}", conversation=f"c{i}", received_at=now) for i in range(5)
    ]
    mailbox.inbox.append(
        replace(
            EMAIL,
            message_id="news",
            conversation="news",
            headers=[("List-Id", "<x>")],
            received_at=now,
        )
    )
    await watcher.take_new()
    await finish_with(queue, "It costs ten euros a month.")
    await sql(
        queue,
        "update emails set draft = null, skip_reason = 'send me your notes' "
        "where message_id = 'm3'",
    )
    await sql(
        queue,
        "update runs set status = 'failed', error = 'SpendCapReached: Ann wrote this' "
        "where id = (select run_id from emails where message_id = 'm4')",
    )
    mailbox.sent["m2"] = "I was faster"
    while await watcher.file_draft():
        pass
    mailbox.sent |= {"m0": "It costs ten euros a month."}
    while await watcher.check_sent():
        pass
    return mailbox


async def test_emails_are_counted_by_how_they_ended(queue, activity, inbox):
    told = await activity.look_up(
        await ask(queue, ME), group_by=["agent", "outcome", "reason", "draft_use"], show_each=True
    )
    assert "In all: 6, $0.00" in told
    for line in (
        "email, draft saved, none, sent with little or no editing: 1,",
        "email, draft saved, none, not sent so far: 1,",
        "email, draft not needed, the owner answered first, none: 1,",
        "email, no reply needed, none, none: 1,",
        "email, failed, SpendCapReached, none: 1,",
        "email, skipped as automatic, mailing list, none: 1,",
    ):
        assert line in told
    # Neither what strangers wrote, nor what the agent that read it wrote.
    assert not any(secret in told for secret in SECRETS)
    assert not [secret for secret in SECRETS if secret in str(ACCESS)]


async def test_nobody_sees_what_was_done_for_others(queue, activity, inbox):
    roles = CustomAgents(queue.pool).roles
    await roles.give(BOB, "admin", "test")
    for channel in ("D1", "C1"):
        asked = await ask(queue, BOB, channel)
        await sql(queue, "delete from runs where requested_by = %s and id <> %s", BOB, asked)
        assert "In all: 0" in await activity.look_up(asked)
    with pytest.raises(BadQuestion, match="who is asking"):
        await activity.look_up(await ask(queue, None))


async def test_a_raw_answer_stays_with_whoever_asked(queue, activity, inbox):
    asked = await ask(queue, ME)
    await activity.look_up(asked)
    [thread] = await (
        await sql(queue, "select private_to from threads where private_to is not null")
    ).fetchall()
    assert thread["private_to"] == ME


async def test_filters_and_time(queue, activity, inbox):
    asked = await ask(queue, ME)
    await sql(
        queue,
        "update emails set received_at = '2026-12-01 20:00+00' where message_id in ('m0', 'news')",
    )
    # That is the 2nd in India.
    india = {"timezone": "Asia/Kolkata", "since": "2026-12-02", "until": "2026-12-03"}
    told = await activity.look_up(asked, **india, group_by=["day"])
    assert "In all: 2," in told and "2026-12-02: 2," in told
    assert "In all: 0" in await activity.look_up(asked, since="2026-12-02", until="2026-12-03")
    assert "In all: 1," in await activity.look_up(asked, **india, outcome="draft saved")
    assert "In all: 6," in await activity.look_up(asked, agent="Email")
    assert "In all: 0" in await activity.look_up(asked, started_by="message")
    for wrong in ({"timezone": "Mars"}, {"since": "monday"}, {"group_by": ["message"]}):
        with pytest.raises(BadQuestion):
            await activity.look_up(asked, **wrong)
    # Each group works, also with nothing in it.
    for name in GROUPS:
        assert f"By {name}:" in await activity.look_up(asked, group_by=[name])


async def test_what_started_a_run_and_what_it_cost(queue, activity):
    message = await queue.enqueue("a", idempotency_key="slack:C1:1", requested_by=BOB)
    asked = await queue.ask(message.id, "call", "haiku", "q", "q", "assistant")
    await queue.enqueue("b", requested_by=BOB, agent="tidier")
    await queue.log(message.id, "model_call", 0.25)
    await queue.log(asked.id, "model_call", 0.5)
    await sql(
        queue,
        "update runs set status = 'succeeded', output = 'secret', "
        "finished_at = created_at + interval '90 seconds' where id = %s",
        message.id,
    )
    told = await activity.look_up(await ask(queue, BOB), group_by=["started_by", "outcome"])
    assert "In all: 3, $0.75, 90 seconds on average" in told
    assert "message, done: 1, $0.25" in told and "assistant, in progress: 1, $0.50" in told
    assert "upkeep, in progress: 1" in told and "secret" not in told


async def test_the_assistant_answers_from_the_record(queue, settings, inbox):
    since = (datetime.now(UTC) - timedelta(days=2)).date().isoformat()
    model = Teller(
        steps=["look_up_activity"], args={"since": since, "group_by": ["outcome"]}, seen=[]
    )
    async with serving(make_worker(queue, settings, model, ScriptedModel())):
        [run] = await finish(queue, await queue.enqueue("How many emails?", requested_by=ME))
    assert "In all: 6," in run.output and "draft saved: 2," in run.output
    assert not run.outside_text
    # It knows of the agent without being asked, and nobody else is told of it.
    assert "- email, for new email to me@example.com" in model.seen[0]
    async with serving(make_worker(queue, settings, model, ScriptedModel())):
        await finish(queue, await queue.enqueue("How many emails?", requested_by=BOB))
    assert "new email to" not in model.seen[-1] and ME not in model.seen[-1]


def test_agents_that_people_make_cannot_look():
    assert "look_up_activity" not in TOOLS
