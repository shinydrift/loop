"""Conversations with a played person. The agent, the person and the judge are scripted."""

import argparse
import re
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from scripted import ScriptedModel

from loop_server import cli
from loop_server.evals import BadCase, Case, Shown, evaluate, turns_from
from loop_server.goals import Goal

ROOT = Path(__file__).parent.parent
KEPT = "person: yes, in role"


class Lines(BaseChatModel):
    """Says one line after the other, for a dollar each, and keeps what it was sent."""

    lines: list[str]
    seen: list[list] = []

    @property
    def _llm_type(self) -> str:
        return "lines"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(messages)
        usage = {"input_tokens": 0, "output_tokens": 1_000_000, "total_tokens": 1_000_000}
        reply = AIMessage(self.lines[len(self.seen) - 1], usage_metadata=usage)
        return ChatResult(generations=[ChatGeneration(message=reply)])


def case(expect=None, **talk):
    talk = {"person": "Ann, a baker.", "wants": "The price.", **talk}
    return {"why": "w", "conversation": talk, "expect": expect or {"must": ["is kind"]}}


async def hold(settings, given, agent=None, person=(), judge=(f"1: yes, ok\n{KEPT}",), **options):
    people, judges = Lines(lines=list(person), seen=[]), Lines(lines=list(judge), seen=[])
    models = iter([agent or ScriptedModel(), judges, people])
    results, costs = await evaluate(
        {"talk": Case.model_validate(given)},
        settings,
        settings,
        lambda _: next(models),
        options.pop("max_usd", Decimal(50)),
        **options,
    )
    return results[0], costs, people, judges


async def test_a_person_talks_to_the_agent_until_they_are_done(queue, settings):
    given = case(
        {"must": ["is kind", "is brief"]}, opening="Hello.", closing="end", facts=["Shut."]
    )
    result, costs, person, judge = await hold(
        settings,
        given,
        None,
        ["How much?", "Bye.\n[done]"],
        [f"1: yes, polite\n2: no, long\n{KEPT}"],
    )
    # The same conversation, as the agent saw it: the fourth message is its fourth.
    said = [line for line in result.text.splitlines() if line.startswith("Person: ")]
    assert said == ["Person: Hello.", "Person: How much?", "Person: Bye.", "Person: end"]
    assert "Agent: answer 4: From Sam Lee (person@eval.invalid, timezone America/New_York)" in (
        result.text
    )
    assert [turn.said for turn in result.turns] == ["Hello.", "How much?", "Bye.", "end"]
    assert result.turns[3].answer.startswith("answer 4")
    assert [step["name"] for step in result.turns[3].steps] == ["Model wrote the answer"]
    # Older results only have the text.
    assert turns_from(result.text, None) == [replace(turn, steps=()) for turn in result.turns]
    used = "Person: a\n\nb\n   (x)\n   (y, failed)\nAgent: (nothing)"
    assert turns_from(used, None) == [Shown("a\n\nb", "(nothing)")]
    assert result.problems == ["is brief (long)"] and not result.void
    assert [verdict.met for _, verdict in result.verdicts] == [True, False]
    assert (costs.agents, costs.simulation, costs.total) == (4, 3, 7)

    # For the person's model, its own messages are the answers.
    system, first, *rest = person.seen[1]
    assert "Ann, a baker." in system.text and "- Shut." in system.text
    assert isinstance(first, HumanMessage)
    assert [type(message) for message in rest] == [AIMessage, HumanMessage] * 2
    assert [message.text for message in rest[::2]] == ["Hello.", "How much?"]
    # The person never hears what they are judged by.
    assert "is kind" not in system.text
    assert '"name": "Sam Lee"' in judge.seen[0][1].text
    assert "is kind" in judge.seen[0][1].text and "Bye." in judge.seen[0][1].text
    async with queue.pool.connection() as conn:
        assert await (await conn.execute("select 1 from runs")).fetchone() is None


async def test_a_conversation_ends_at_its_limit(queue, settings):
    result, costs, person, _ = await hold(settings, case(max_messages=2), None, ["a", "b", "c"])
    assert len(person.seen) == 2 and not result.problems


async def test_the_judge_sees_what_the_agent_really_did(queue, settings):
    agent = ScriptedModel(steps=["remember"], args={"note": "Likes rye."})
    given = case({"tools": ["remember"], "never": ["answer 1"], "must": ["is kind"]})
    result, _, _, judge = await hold(settings, given, agent, ["Remember rye.\n[done]"])
    assert result.problems == ["Says 'answer 1'."] and len(result.verdicts) == 1
    assert '"tool": "remember"' in judge.seen[0][1].text and "Likes rye." in judge.seen[0][1].text
    assert "(remember)" in result.text


async def test_nobody_approves_anything(queue, settings):
    args = {"name": "haiku", "instructions": "Write one.", "tools": []}
    agent = ScriptedModel(steps=["save_agent"], args=args)
    given = {**case(closing="end"), "role": "builder"}
    result, _, person, judge = await hold(settings, given, agent, ["Make an agent."])
    assert "Waits for the person's yes." in judge.seen[0][1].text
    # It ends there, as the agent can do nothing until someone answers.
    assert len(person.seen) == 1 and "Person: end" not in result.text


async def test_a_skill_reaches_the_agent_and_the_judge(queue, settings):
    settings = settings.model_copy(update={"skills_path": ROOT / "skills"})
    agent = ScriptedModel(steps=["open_skill"], args={"name": "uber-eats-seller"}, offered=[])
    given = {**case({"tools": ["open_skill"], "must": ["is kind"]}), "skills": ["uber-eats-seller"]}
    result, _, _, judge = await hold(settings, given, agent, ["Hi\n[done]"])
    assert not result.problems and "open_skill" in agent.offered
    assert "told_beforehand" in judge.seen[0][1].text and "| Lite | 20%" in judge.seen[0][1].text


async def test_a_missing_skill_is_found_before_anything_is_spent(queue, settings):
    with pytest.raises(BadCase, match="talk: the skill no-such-skill cannot be used"):
        await hold(settings, {**case(), "skills": ["no-such-skill"]})


@pytest.mark.parametrize(
    ("person", "judge", "problem"),
    [
        (["[done]"], [], "wrote nothing"),
        (["Hi\n[done]"], ["1: yes\nperson: no, made up a shop"], "left their role: made up a shop"),
        (["Hi\n[done]"], ["All good!"], "did not say whether the person"),
    ],
)
async def test_what_is_not_the_agents_fault_is_void(queue, settings, person, judge, problem):
    result, *_ = await hold(settings, case(), None, person, judge)
    assert result.void and problem in result.problems[0]


async def test_the_limit_covers_the_person_and_the_judge(queue, settings):
    result, costs, *_ = await hold(settings, case(), None, ["Hi", "Hi"] * 5, max_usd=Decimal(3))
    assert "DayLimitReached" in result.problems[0] and not result.void
    assert costs.total == 3 and result.text.startswith("Person: Hi")


async def test_a_requirement_without_a_verdict_is_not_met(queue, settings):
    given = case({"must": ["a", "b"]})
    result, *_ = await hold(settings, given, None, ["Hi\n[done]"], [f"1: yes\n{KEPT}"])
    assert result.problems == ["b (the judge gave no clear answer)"]


async def test_a_goal_that_never_came_up_is_untested(queue, settings):
    given, judge = case({"must": ["a", "b"]}), f"1: yes\n2: untested, no time\n{KEPT}"
    result, _, _, judged = await hold(settings, given, None, ["Hi\n[done]"], [judge])
    assert result.problems == [] and [v.met for _, v in result.verdicts] == [True, None]
    # The judge needs the time to check what was booked for when.
    assert re.search(r'"at": "\w{3} \d\d \w{3} \d{4} \d\d:\d\d"', judged.seen[0][1].text)
    nothing = f"1: untested\n2: untested\n{KEPT}"
    result, *_ = await hold(settings, given, None, ["Hi\n[done]"], [nothing])
    assert result.void and "never came to any" in result.problems[0]


async def test_the_command_tells_void_from_failed(queue, settings, monkeypatch, capsys, tmp_path):
    for name in ("one", "two"):
        (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(case()))

    async def run(judge, name):
        models = iter(
            [ScriptedModel(), Lines(lines=[judge], seen=[]), Lines(lines=["Hi\n[done]"], seen=[])]
        )
        monkeypatch.setattr(cli, "make_model", lambda _: next(models))
        args = argparse.Namespace(
            folder=tmp_path, names=[name], model=None, judge=None, person=None,
            max_usd=Decimal(50), repeat=1, show=True,
        )  # fmt: skip
        await cli.run_evals(settings, args)

    await run(f"1: yes, it is\n{KEPT}", "one")
    text = capsys.readouterr().out
    assert "pass one (1 of 1 goals met)" in text and "+ is kind (it is)" in text
    assert "for $3.00" in text and "$2.00 of it was for the played people" in text
    with pytest.raises(SystemExit):
        await run("1: yes\nperson: no, wandered off", "two")
    text = capsys.readouterr().out
    assert "void two" in text and "0 of 1 cases passed" in text and "1 void" in text


async def test_a_conversation_is_judged_by_the_goals_of_the_agent(queue, settings):
    goals = [Goal(uuid4(), text, "ann@acme.test", None) for text in ("is polite", "is right")]
    given = {"conversation": {"wants": "The price."}, "goals": [str(goals[0].id)]}
    result, _, _, judge = await hold(
        settings, given, None, ["How much?\n[done]"], [f"1: yes, it is\n{KEPT}"], goals=goals
    )
    assert [(text, one.met) for text, one in result.verdicts] == [("is polite", True)]
    asked = "\n".join(message.text for message in judge.seen[0])
    assert "Goals of the assistant:\n1: is polite" in asked and "is right" not in asked
    result, *_ = await hold(
        settings, given, None, ["How much?\n[done]"], [f"1: untested\n{KEPT}"], goals=goals
    )
    assert result.void and "None of the agent's goals" in result.problems[0]
