"""The scoring of agents, with scripted models in place of real ones."""

import argparse
import re
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
import yaml
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from scripted import ScriptedModel
from test_custom import for_email
from test_email import EMAIL, FakeMailbox

from loop_server import cli, evals, memory, pulls
from loop_server.email import EmailWatcher
from loop_server.evals import BadCase, Case, Expect, Outcome, evaluate, fixed_problems, load
from loop_server.goals import Goal
from loop_server.memory import Memory, learn_from
from loop_server.pulls import PullRequest, prompt
from loop_server.scores import Scores
from loop_server.skills import Skills

FOLDER = Path(__file__).parent.parent / "evals"
EMAIL_CASE = {"why": "w", "email": {"sender": "Ann <a@x.example>", "subject": "S", "body": "B"}}


class Judge(ScriptedModel):
    """Says no to every requirement that has "bad" in it, and that "elsewhere" does not apply."""

    seen: list[str] = []

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(messages[-1].text)
        listed = re.findall(r"^(\d+): (.*)", messages[-1].text, re.M)
        reply = "\n".join(
            f"{number}: "
            + ("no, it is bad" if "bad" in text else "untested" if "elsewhere" in text else "yes")
            for number, text in listed
        )
        usage = {"input_tokens": 0, "output_tokens": 1_000_000, "total_tokens": 1_000_000}
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(reply, usage_metadata=usage))]
        )


async def score(settings, model, cases, judge=None, max_usd=50, **options):
    models = iter([model, judge or Judge()])
    cases = {name: Case.model_validate(case) for name, case in cases.items()}
    results, costs = await evaluate(
        cases, settings, settings, lambda _: next(models), Decimal(max_usd), **options
    )
    return {result.name: result for result in results}, costs.total


def databases(database_url):
    with psycopg.connect(database_url) as conn:
        return {name for (name,) in conn.execute("select datname from pg_database")}


async def test_cases_are_scored_apart_from_the_live_data(queue, settings, database_url):
    await Memory(queue.pool).add("api", "live note")
    judge = Judge(seen=[])
    model = ScriptedModel(steps=["write_draft"], args={"body": "It costs 5 euros."})
    good = {**EMAIL_CASE, "notes": ["Be brief."], "expect": {"outcome": "draft", "must": ["ok"]}}
    results, cost = await score(
        settings,
        model,
        {
            "good": good,
            "judged": {**EMAIL_CASE, "expect": {"must": ["fine", "a bad one"]}},
            "fixed": {**EMAIL_CASE, "expect": {"never": ["5 EUROS"], "must": ["not asked"]}},
            "kind": {**EMAIL_CASE, "expect": {"outcome": "skip"}},
        },
        judge,
    )
    assert results["good"].problems == []
    assert results["good"].text == "It costs 5 euros."
    [turn] = results["good"].turns
    assert "Write a draft" in [step["name"] for step in turn.steps]
    assert turn.said.startswith("From ") and turn.is_text and turn.answer == "It costs 5 euros."
    assert results["judged"].problems == ["a bad one (it is bad)"]
    assert results["fixed"].problems == ["Says '5 EUROS'."]
    assert results["kind"].problems == ["Expected skip, got draft."]
    # Two model calls for each case, and one more for each of the two that were judged.
    assert cost == 10 and len(judge.seen) == 2
    assert any("Be brief." in seen for seen in judge.seen)
    async with queue.pool.connection() as conn:
        for table in ("runs", "emails", "run_events"):
            assert (await (await conn.execute(f"select 1 from {table}")).fetchall()) == []
    assert evals.DATABASE not in databases(database_url)


async def test_the_other_kinds_of_case(queue, settings):
    edit = {"why": "w", "edit": {"draft": "a", "sent": "b"}}
    learner = ScriptedModel(steps=["add_note"], args={"text": "Be brief."})
    results, _ = await score(
        settings,
        learner,
        {
            "new": {**edit, "expect": {"outcome": "saved", "contains": ["brief"]}},
            "none": {**edit, "expect": {"outcome": "nothing"}},
        },
    )
    assert not results["new"].problems and results["none"].problems
    change = {"file": "a.py", "patch": "+x"}
    pull = {"why": "w", "pull_request": {"title": "Faster", "changes": [change]}}
    results, _ = await score(
        settings,
        ScriptedModel(),
        {
            "pull": {**pull, "expect": {"contains": ["Faster", "a.py"]}},
            "slack": {"why": "w", "message": "hi", "expect": {"tools": ["remember"]}},
        },
        repeat=2,
    )
    assert not results["pull"].problems
    assert results["slack"].problems == ["Did not use remember."]


async def test_the_spending_limit_and_errors_count_as_failures(queue, settings, database_url):
    case = {**EMAIL_CASE, "expect": {"outcome": "draft"}}
    results, cost = await score(settings, ScriptedModel(), {"a": case}, max_usd=1)
    assert results["a"].problems  # It wrote no draft.
    model = ScriptedModel(steps=["write_draft"], args={"body": "x"})
    results, cost = await score(settings, model, {"a": case}, max_usd=1)
    assert "DayLimitReached" in results["a"].problems[0] and cost == 1

    class Broken(ScriptedModel):
        def _generate(self, *args, **kwargs):
            raise RuntimeError("no such key")

    results, _ = await score(settings.model_copy(update={"concurrency": 1}), Broken(), {"a": case})
    assert "no such key" in results["a"].problems[0]
    assert evals.DATABASE not in databases(database_url)


def test_an_unclear_verdict_is_a_failure():
    def judged(requirements, reply):
        return evals._missed(evals.judged(requirements, reply))

    assert judged(["a", "b"], "1: yes\n2: Yes.") == []
    assert judged(["a", "b"], "**1:** yes\n- 2. no - too long") == ["b (too long)"]
    assert len(judged(["a", "b"], "All good!")) == 2
    assert len(judged(["a", "b"], "1: yes")) == 1


def test_fixed_rules():
    outcome = Outcome("draft", "One two three", ["write_draft"])
    assert fixed_problems(Expect(max_words=3, contains=["TWO"], outcome="draft"), outcome) == []
    assert len(fixed_problems(Expect(max_words=2, contains=["four"], never=["one"]), outcome)) == 3


def test_the_starter_cases_are_valid_and_reach_every_kind():
    cases = {n: c for n, c in load(FOLDER).items() if not n.startswith("private/")}
    assert {case.agent for case in cases.values()} == {
        "email", "learner", "pull_requests", "assistant",
    }  # fmt: skip
    assert all(case.conversation or evals.message_for(case) for case in cases.values())
    skills = Skills(FOLDER.parent / "skills", had=["uber-eats-seller"])
    evals._check(cases, skills, None, evals.Reach())
    assert set(load(FOLDER, ["receipt"])) == {"email/receipt"}


@pytest.mark.parametrize(
    "change",
    [
        {"expect": {}},
        {"expect": {"neverr": ["x"]}},
        {"expect": {"outcome": "saved"}},
        {"expect": {"outcome": "draft"}, "message": "two inputs"},
        {"expect": {"outcome": "draft"}, "email": None},
        {"expect": {"outcome": "draft"}, "skills": ["status-update"]},
    ],
)
def test_a_case_that_checks_nothing_is_refused(tmp_path, change):
    (tmp_path / "a.yaml").write_text(yaml.safe_dump({**EMAIL_CASE, **change}))
    with pytest.raises(BadCase, match=re.escape(str(tmp_path / "a.yaml"))):
        load(tmp_path)


async def end(queue, run_id, output="answer"):
    async with queue.pool.connection() as conn:
        await conn.execute(
            "update runs set status = 'succeeded', finished_at = now(), output = %s where id = %s",
            (output, run_id),
        )


async def saved(queue, tmp_path, search, learning=False, **expect):
    text = await evals.save(queue, search, learning, "It was wrong", Expect(**expect))
    (tmp_path / "saved.yaml").write_text(text)
    return load(tmp_path)["saved"]


async def test_a_real_email_becomes_a_case(queue, tmp_path):
    mailbox, notes = FakeMailbox(), Memory(queue.pool)
    await for_email(queue, mailbox.address)
    watcher = EmailWatcher(queue, mailbox)
    await notes.add(mailbox.address, "Be brief.")
    await notes.add("someone else", "Not mine.")
    await watcher.take_new()
    mailbox.inbox.append(EMAIL)
    await watcher.take_new()
    async with queue.pool.connection() as conn:
        run = await (await conn.execute("select * from runs")).fetchone()
        await conn.execute("update emails set draft = 'Line one\nIt costs 5.'")
    with pytest.raises(BadCase, match="no finished run"):
        await saved(queue, tmp_path, "prices", must=["x"])
    await end(queue, run["id"])
    await notes.add(mailbox.address, "Learned too late.", "learned")

    case = await saved(queue, tmp_path, "prices", must=["Names no price"], outcome="draft")
    # What the agent would get now is exactly what it got then.
    assert evals.message_for(case) == run["message"]
    assert case.notes == ["Be brief."] and case.learned_notes == []
    assert case.got == "Line one\nIt costs 5."
    assert await saved(queue, tmp_path, str(run["id"]), never=["5"])

    async with queue.pool.connection() as conn:
        email = await (await conn.execute("select id from emails")).fetchone()
        await learn_from(conn, mailbox.address, "draft", "sent\n\nfoo", f"learn:{email['id']}")
        learned = await (
            await conn.execute("select * from runs where agent = %s", (memory.LEARNER,))
        ).fetchone()
    await end(queue, learned["id"])
    case = await saved(queue, tmp_path, "prices", learning=True, outcome="nothing")
    assert evals.message_for(case) == learned["message"]


async def test_a_real_pull_request_and_message_become_cases(queue, tmp_path):
    pull = PullRequest(3, "Faster", "ann", "Why\nnot", "main", False, "open", EMAIL.received_at)
    files = [
        {"filename": "a.py", "status": "modified", "patch": "@@\n+x"},
        {"filename": "b.png", "status": "added"},
    ]
    files = [{**file, "additions": 2, "deletions": 1} for file in files]
    message = prompt("acme/shop", pull, files, True)
    run = await queue.enqueue(message, agent=pulls.AGENT)
    await end(queue, run.id)
    async with queue.pool.connection() as conn:
        await conn.execute("insert into repositories values ('acme/shop', 0, now())")
        await conn.execute(
            "insert into pull_requests (id, repository, number, title, author, run_id) "
            "values (%s, 'acme/shop', 3, 'Faster', 'ann', %s)",
            (run.id, run.id),
        )
    case = await saved(queue, tmp_path, "acme/shop#3", max_words=100)
    assert evals.message_for(case) == message

    first = await queue.enqueue("From Ann:\nList the teapots", requested_by="U1")
    later = await queue.enqueue("and the kettles", first.thread_id, requested_by="U1")
    await end(queue, first.id)
    await end(queue, later.id)
    assert (await saved(queue, tmp_path, "teapots", must=["x"])).message == first.message
    with pytest.raises(BadCase, match="later message"):
        await saved(queue, tmp_path, "kettles", must=["x"])


async def test_the_command_says_what_failed(queue, settings, monkeypatch, capsys):
    models = iter([ScriptedModel(steps=["skip_email"], args={"reason": "receipt"}), Judge()])
    monkeypatch.setattr(cli, "make_model", lambda _: next(models))
    args = argparse.Namespace(
        folder=FOLDER, names=["receipt", "missing-price"], model=None, judge=None, person=None,
        max_usd=Decimal(50), repeat=1, show=False,
    )  # fmt: skip
    with pytest.raises(SystemExit) as stopped:
        await cli.run_evals(settings, args)
    assert stopped.value.code == 1
    text = capsys.readouterr().out
    assert "pass email/receipt" in text and "FAIL email/missing-price" in text
    assert "Expected draft, got skip." in text and "1 of 2 cases passed" in text
    [run] = await Scores(queue.pool).runs()
    assert (run.passed, run.cases, run.void) == (1, 2, 0)
    missed, passed = await Scores(queue.pool).results(run.id)
    assert (missed.name, missed.agent, passed.name) == (
        "email/missing-price",
        "email",
        "email/receipt",
    )
    assert "Expected draft, got skip." in missed.problems


def goal(text):
    return Goal(uuid4(), text, "ann@acme.test", None)


async def test_the_goals_of_the_agent_count_in_its_tests(queue, settings):
    ok, bad, elsewhere = goals = goal("ok"), goal("bad"), goal("elsewhere")
    told = {"message": "hi"}
    judge = Judge(seen=[])
    results, _ = await score(
        settings,
        ScriptedModel(),
        {
            "all": told,
            "some": {**told, "goals": [str(ok.id), str(elsewhere.id)]},
            "own": {**told, "goals": [str(ok.id)], "expect": {"must": ["ok", "a bad one"]}},
            "says-nothing": {**told, "goals": [str(elsewhere.id)]},
            "gone": {**told, "goals": [str(uuid4())]},
            "none": {**told, "goals": [], "expect": {"contains": ["answer"]}},
            # The goals of loop itself are not for its other agents.
            "email": {**EMAIL_CASE, "expect": {"must": ["fine"]}},
        },
        judge,
        goals=goals,
    )
    met = {name: [one.met for _, one in result.verdicts] for name, result in results.items()}
    assert met["all"] == [True, False, None] and results["all"].problems == ["bad (it is bad)"]
    assert met["some"] == [True, None] and not results["some"].problems
    # One that the test asks for itself is not asked twice.
    assert [text for text, _ in results["own"].verdicts] == ["ok", "a bad one"]
    for name in ("says-nothing", "gone"):
        assert results[name].void and not results[name].verdicts[1:]
    assert "no goal that this test checks" in results["gone"].problems[0]
    assert met["none"] == [] and not results["none"].problems and met["email"] == [True]
    # Nothing was spent on the two that check nothing, or nothing that needs a judge.
    assert len(judge.seen) == 5


def test_files_have_to_expect_something(tmp_path):
    (tmp_path / "empty.yaml").write_text("message: hi")
    with pytest.raises(BadCase, match="always pass"):
        load(tmp_path)
