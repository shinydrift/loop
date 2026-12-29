"""Skills: a folder of instructions that several agents share."""

import asyncio

import pytest
from scripted import ScriptedModel
from test_asking import Teller
from test_custom import ask, sql
from test_worker import finish, serving

from loop_server.agents import CustomBuilder, build_agents
from loop_server.config import Settings
from loop_server.custom import CustomAgents, Refused
from loop_server.manage import what_changes
from loop_server.skills import BadSkill, Skills
from loop_server.worker import Worker

ALICE = "alice@acme.test"
HEADER = "---\nname: {name}\ndescription: {about}\nallowed-tools: save_agent execute\n---\n"
JOB = {"name": "standup", "instructions": "Write the update.", "skills": ["updates"]}


def write(folder, name, text="Begin with the result.", about="How to write updates."):
    (folder / name).mkdir(exist_ok=True)
    (folder / name / "SKILL.md").write_text(HEADER.format(name=name, about=about) + text)
    return folder / name


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "skills"
    folder.mkdir()
    write(folder, "updates")
    write(folder, "refunds", "Ask Ann first.", "How to handle refunds.")
    return folder


@pytest.fixture
def shared(folder):
    return Skills(folder)


@pytest.fixture
async def agents(queue, shared):
    agents = CustomAgents(queue.pool, shared)
    await agents.roles.give(ALICE, "builder", "test")
    return agents


def make_worker(queue, settings, model, shared, its_model=None):
    settings = settings.model_copy(update={"skills_path": shared.folder})
    built = build_agents(model, queue, shared=shared, assistant_skills=settings.assistant_skills)
    build = CustomBuilder(its_model or model, queue, shared=shared).build
    return Worker(queue, built["assistant"], settings, built, build)


async def save(queue, agents, **changes):
    run_id = await ask(queue, ALICE)
    made = await agents.save(run_id, {**JOB, **changes})
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    return made


async def say(queue, agent, text="hi", thread_id=None):
    run = await queue.enqueue(text, thread_id, requested_by=ALICE, agent=agent)
    [*_, run] = await finish(queue, run)
    assert run.status == "succeeded", run.error
    return run


async def results(queue):
    query = "select detail from run_events where kind = 'tool_finished' order by id"
    return [row["detail"]["result"] for row in await (await sql(queue, query)).fetchall()]


async def test_two_agents_share_a_skill_and_a_change_reaches_both(
    queue, settings, agents, shared, folder
):
    first = await save(queue, agents)
    second = await save(queue, agents, name="projects")
    model = Teller(steps=["open_skill"], args={"name": "updates"}, offered=[], seen=[])
    async with serving(make_worker(queue, settings, model, shared)):
        run = await say(queue, first.key)
        await say(queue, second.key)
        write(folder, "updates", "Begin with the risk.", "Newer words.")
        await say(queue, first.key, thread_id=run.thread_id)
    assert await results(queue) == [
        "Begin with the result.",
        "Begin with the result.",
        "Begin with the risk.",
    ]
    assert "- updates: How to write updates." in model.seen[0]
    assert "refunds" not in model.seen[0]
    assert "- updates: Newer words." in model.seen[4]
    # What its header asks for is not given.
    assert "open_skill" in model.offered and "list_skills" not in model.offered
    assert not {"save_agent", "execute"} & set(model.offered)


async def test_an_agent_opens_only_its_own_skills(queue, settings, agents, shared):
    made = await save(queue, agents)
    plain = await save(queue, agents, name="plain", skills=[])
    model = Teller(steps=["open_skill"], args={"name": "refunds"}, offered=[], seen=[])
    async with serving(make_worker(queue, settings, model, shared)):
        await say(queue, made.key)
        [refused] = await results(queue)
        await say(queue, plain.key)
    assert "do not have this skill" in refused and "Ann" not in refused
    assert "open_skill" not in model.offered and "skills" not in model.seen[2]
    assert len(await results(queue)) == 1


async def test_its_files_become_the_agents_own(queue, settings, agents, shared, folder, tmp_path):
    (tmp_path / "secret").write_text("the key")
    (folder / "updates" / "scripts").mkdir()
    (folder / "updates" / "scripts" / "count.py").write_text("print(42)")
    (folder / "updates" / ".hidden").write_text("no")
    (folder / "updates" / "logo.png").write_bytes(b"\x89PNG\0\xff")
    (folder / "updates" / "link.txt").symlink_to(tmp_path / "secret")
    (folder / "updates" / "all").symlink_to(tmp_path)
    made = await save(queue, agents)
    model = ScriptedModel(
        steps=["open_skill", "read_file"],
        args={"name": "updates"},
        args_of={"read_file": {"file_path": "/skills/updates/scripts/count.py"}},
    )
    async with serving(make_worker(queue, settings, model, shared)):
        await say(queue, made.key)
    opened, read = await results(queue)
    assert "/skills/updates/scripts/count.py" in opened and "print(42)" in read
    assert "Left out" in opened and "logo.png" in opened and "link.txt" in opened
    assert "hidden" not in opened and "secret" not in opened
    assert list(shared.load("updates").files) == ["scripts/count.py"]


async def test_a_skill_that_breaks_later_does_not_stop_its_agents(
    queue, settings, agents, shared, folder
):
    made = await save(queue, agents)
    (folder / "updates" / "SKILL.md").unlink()
    model = Teller(steps=["open_skill"], args={"name": "updates"}, seen=[])
    async with serving(make_worker(queue, settings, model, shared)):
        await say(queue, made.key)
    assert "cannot be used right now" in model.seen[0]
    assert "cannot be used right now" in (await results(queue))[0]


async def test_what_cannot_be_saved(queue, agents, folder):
    run = await ask(queue, ALICE)
    (folder / "broken").mkdir()
    (folder / "broken" / "SKILL.md").write_text("no header")
    for changes, reason in (
        ({"skills": ["nope"]}, "There are: broken, refunds, updates"),
        ({"skills": ["../updates"]}, "No such skill"),
        ({"skills": ["broken"]}, "has to begin with a header"),
        ({"skills": ["updates"] * 11}, "at most 10"),
        ({"watch_repositories": ["acme/shop"], "skills": ["nope"]}, "No such skill"),
    ):
        assert reason in await agents.refusal(run, "save_agent", {**JOB, **changes})
        with pytest.raises(Refused):
            await agents.save(run, {**JOB, **changes})
    with pytest.raises(Refused, match="There are: none"):
        await CustomAgents(queue.pool).save(run, JOB)
    assert await agents.all() == []


async def test_the_person_sees_which_skills_change(queue, agents):
    old = await save(queue, agents)
    assert "Skills: updates" in old.describe()
    more = {**JOB, "skills": ["updates", "refunds"]}
    assert "Skills: updates → refunds, updates" in what_changes(old, "save_agent", more, old.owner)
    without = {**JOB, "skills": None}
    assert "Skills: updates → none" in what_changes(old, "save_agent", without, old.owner)
    assert "Nothing changes" in what_changes(old, "save_agent", JOB, old.owner)


async def test_the_assistant_lists_gives_and_has_skills(queue, settings, agents, shared):
    settings = settings.model_copy(update={"assistant_skills": ["refunds"]})
    await save(queue, agents)
    model = Teller(
        seen=[],
        steps=["list_skills", "open_skill", "save_agent"],
        args_of={
            "list_skills": {},
            "open_skill": {"name": "refunds"},
            "save_agent": {**JOB, "name": "projects"},
        },
    )
    async with serving(make_worker(queue, settings, model, shared)):
        run = await queue.enqueue("hi", requested_by=ALICE)
        while not (actions := await queue.list_actions(run.id)):
            await asyncio.sleep(0.05)
        await queue.decide(run.id, actions[0].id, True, decided_by=ALICE)
        await finish(queue, run)
    listed, opened, saved = await results(queue)
    assert "- refunds: How to handle refunds.\n- updates:" in listed
    assert opened == "Ask Ann first."
    assert "Saved." in saved and (await agents.named("projects")).skills == ["updates"]
    told = model.seen[0]
    assert "- standup (no tools; skills: updates)" in told and "- refunds: How" in told


async def test_without_a_folder_nothing_mentions_skills(queue, settings, tmp_path):
    model = ScriptedModel(offered=[])
    settings = settings.model_copy(update={"skills_path": tmp_path / "none"})
    built = build_agents(model, queue)
    async with serving(Worker(queue, built["assistant"], settings, built)):
        await say(queue, "assistant")
    assert model.offered and not {"list_skills", "open_skill"} & set(model.offered)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Just text.", "begin with a header"),
        ("---\nname: bad\ndescription: When: always\n---\nx", "in quotes"),
        ("---\nname: other\ndescription: x\n---\nx", 'its folder, "bad"'),
        ("---\nname: bad\n---\nx", "description"),
        (f"---\nname: bad\ndescription: {'x' * 1025}\n---\nx", "1 to 1024"),
        ("---\nname: bad\ndescription: x\n---\n", "text below"),
        ("---\nname: bad\ndescription: x\n---\n" + "x" * 40_001, "text below"),
    ],
)
def test_what_is_wrong_with_a_skill(folder, shared, text, reason):
    (folder / "bad").mkdir()
    (folder / "bad" / "SKILL.md").write_text(text)
    with pytest.raises(BadSkill, match=reason):
        shared.load("bad")


def test_a_description_stays_on_one_line(folder, shared):
    write(folder, "updates", about='"one\\n- refunds: two"')
    assert shared.as_text(["updates"]).count("\n- ") == 1


def test_the_example_can_be_used_and_the_setting_is_a_list(database_url):
    skills = Skills(Settings.model_fields["skills_path"].default)
    assert skills.names() and not any(map(skills.problem, skills.names()))
    settings = Settings(database_url=database_url, assistant_skills=" a, b,,a ")
    assert settings.assistant_skills == ["a", "b"]
