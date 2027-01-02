"""The parts of the loop-server command. supervise.py starts them."""

import argparse
import asyncio
import json
import logging
import signal
import sys
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import aiohttp
import uvicorn
from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph
from psycopg.errors import UndefinedTable

from loop_server import conversations, email, evals, pulls, scores
from loop_server.agents import CustomBuilder, build_agents, build_itself, its_github
from loop_server.api import create_app
from loop_server.cases import Cases
from loop_server.changes import Changes
from loop_server.check import problem_with
from loop_server.config import (
    ApiSettings,
    EmailSettings,
    GitHubSettings,
    GmailClientSettings,
    Settings,
    SlackSettings,
    UiSettings,
)
from loop_server.connections import make_connections
from loop_server.custom import Refused
from loop_server.db import RunQueue, migrate, open_pool
from loop_server.documents import make_documents
from loop_server.gmail import Gmail, login
from loop_server.goals import Goal, Goals
from loop_server.inboxes import Inboxes
from loop_server.knowledge import make_knowledge
from loop_server.loom import Loom, make_loom, write_keys
from loop_server.memory import BadNote, Memory
from loop_server.models import Models, make_model
from loop_server.outlook import Outlook
from loop_server.people import as_person
from loop_server.plugins import Added, Plugins, shipped
from loop_server.practice import Runner
from loop_server.roles import ROLES, Role, Roles
from loop_server.signin import GMAIL, OUTLOOK, make_sign_ins
from loop_server.skills import make_skills
from loop_server.slack import run_slack
from loop_server.supervise import WATCHED
from loop_server.toolbox import Toolbox
from loop_server.traces import ITSELF
from loop_server.ui import create_ui
from loop_server.worker import Worker


def stop_on_signal() -> asyncio.Event:
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    return stop


async def run_worker(settings: Settings) -> None:
    stop = stop_on_signal()
    async with open_pool(settings.database_url, settings.concurrency + 4) as pool:
        queue = RunQueue(pool)
        model = make_model(settings)
        sign_ins, loom = make_sign_ins(pool, settings), make_loom(settings)
        known, written = make_knowledge(settings), make_documents(settings)
        shared = make_skills(settings, pool)
        connected = make_connections(pool, settings, sign_ins)
        parts = (sign_ins, settings.sandbox_folder, loom, known, written, shared, connected)
        models = Models(settings)

        own = (*parts, settings.assistant_skills, models)

        async def itself(other: BaseChatModel | None) -> CompiledStateGraph:
            github = await its_github(connected) if sign_ins and sign_ins.github else []
            modes = await Toolbox(pool).modes()
            return build_itself(other or model, queue, *own, github, modes)

        agents, custom = build_agents(model, queue, *own), CustomBuilder(model, queue, *parts)
        tests = Runner(pool, settings, models, shared, loom, known, written, connected)
        testing = asyncio.create_task(tests.serve(stop))
        listening = asyncio.create_task(Changes(pool, loom).serve(stop)) if loom else None
        await Worker(
            queue,
            agents["assistant"],
            settings,
            agents,
            custom.build,
            models,
            itself,
        ).serve(stop)
        if listening:
            # It could be waiting for an answer. What it had not saved, it asks for again.
            listening.cancel()
        await testing


async def serve_slack(settings: SlackSettings) -> None:
    stop = stop_on_signal()
    async with open_pool(settings.database_url) as pool:
        await run_slack(RunQueue(pool), settings, stop)


async def watch_github(settings: GitHubSettings) -> None:
    stop = stop_on_signal()
    async with (
        open_pool(settings.database_url) as pool,
        aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=60)) as session,
    ):

        def connect(token: str) -> pulls.GitHub:
            return pulls.GitHub(session, token)

        sign_ins = make_sign_ins(pool, settings)
        await pulls.Watching(RunQueue(pool), connect, sign_ins).serve(
            stop, settings.github_check_seconds
        )


async def watch_email(settings: EmailSettings) -> None:
    stop = stop_on_signal()
    async with (
        open_pool(settings.database_url) as pool,
        aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=60)) as session,
    ):
        sign_ins = make_sign_ins(pool, settings)

        def gmail(token: str) -> Gmail:
            return Gmail(session, settings, token)

        def outlook(person: str) -> Outlook:
            async def token() -> str:
                renew = sign_ins.outlook.renew
                return await sign_ins.token(person, OUTLOOK, "Outlook", renew)

            return Outlook(session, token)

        inboxes = Inboxes(
            RunQueue(pool),
            gmail if settings.has_gmail else None,
            sign_ins,
            settings.gmail_refresh_token.get_secret_value(),
            outlook if settings.has_outlook else None,
        )
        await inboxes.serve(stop, settings.email_check_seconds, settings.poll_seconds)


async def report_email(settings: Settings, days: int) -> None:
    async with open_pool(settings.database_url) as pool:
        print(await email.report(RunQueue(pool), days))


async def report_usage(settings: Settings, days: int) -> None:
    async with open_pool(settings.database_url) as pool:
        print(await conversations.usage(pool, days))


async def login_gmail(host: str, port: int, person: str | None) -> None:
    client, settings = GmailClientSettings(), Settings()
    if person and not (person := as_person(person)):
        sys.exit("Give the person's email address with --person.")
    token = await login(client, host, port)
    async with (
        open_pool(settings.database_url) as pool,
        aiohttp.ClientSession(trust_env=True) as session,
    ):
        if sign_ins := make_sign_ins(pool, settings):
            gmail = Gmail(session, client, token)
            await gmail.connect()
            person = person or as_person(gmail.address)
            await sign_ins.save(person, gmail.address, {"refresh_token": token}, GMAIL)
            # Whoever runs the server needs no admin for that.
            if GMAIL not in await sign_ins.mail_on():
                await Plugins(pool).install(shipped()[GMAIL], {}, Added(), person)
            print(f"Signed in. The inbox {gmail.address} is connected for {person}.")
            return
    print(
        f"Signed in. Put this line in .env, and keep it secret:\n\nLOOP_GMAIL_REFRESH_TOKEN={token}"
    )


async def change_memory(settings: Settings, args: argparse.Namespace) -> None:
    async with open_pool(settings.database_url) as pool:
        owner = args.owner
        if owner is None:
            async with pool.connection() as conn:
                inboxes = await (await conn.execute("select address from mailboxes")).fetchall()
            if len(inboxes) != 1:
                sys.exit("Say whose notes with --owner: an email address or api.")
            owner = inboxes[0]["address"]
        notes = Memory(pool)
        if args.change == "add":
            try:
                for text in args.values:
                    await notes.add(owner, text)
            except BadNote as error:
                sys.exit(str(error))
        elif args.change:
            for value in args.values:
                if not value.isdecimal() or not await notes.set_removed(
                    owner, int(value), args.change == "remove"
                ):
                    sys.exit(f"Nothing to {args.change}: note {value}.")
        print(f"Notes for {owner}")
        for note in await notes.notes(owner, removed=args.all):
            gone = ", removed" if note.removed_at else ""
            print(f"{note.id:>5}  {note.text}  ({note.source} {note.created_at:%d %b %Y}{gone})")


async def change_roles(settings: Settings, email: str | None, role: Role | None) -> None:
    async with open_pool(settings.database_url) as pool:
        roles = Roles(pool)
        if email:
            person = as_person(email)
            if role is None or person is None:
                sys.exit("Give the email address of the person's Slack account, and a role.")
            await roles.give(person, role, "command line")
        for user, has in (await roles.all()).items():
            print(f"{user}  {has}")


async def add_goals(settings: Settings, email: str) -> None:
    """Gives the agents of this person the goals that come with loop's tests, by what starts them,
    and those for email and pull requests a copy of the tests too.

    They pay for the weekly reading, as if they had switched the goals on themselves."""
    person = as_person(email)
    async with open_pool(settings.database_url) as pool:
        goals = Goals(pool)
        may = await goals.subjects(person) if person else []
        if not may:
            sys.exit(f"{email} may not change any agent. See: loop-server roles")
        agents = {one.id: one for one in await goals.agents.all()}
        kinds = {id: evals.kind_of(one) for id, one in agents.items()} | {None: ITSELF}
        shipped, cases = evals.load(scores.folder()), Cases(pool, scores.folder())
        for kind, texts in evals.load_goals(scores.folder()).items():
            names = [one.name for one in may if kinds[one.id] == kind]
            if not names:
                continue
            fitting = {
                name: case
                for name, case in shipped.items()
                if case.agent == kind and not name.startswith("private/")
            }
            try:
                for text in texts:
                    await goals.add(person, text, names)
                for agent in [agents[one.id] for one in may if one.id and one.name in names]:
                    there = await cases.all(agent.id)
                    for name in fitting.keys() - there.keys():
                        body = fitting[name].model_dump_json(exclude_defaults=True)
                        await cases.save(agent, name, body, person)
            except Refused as error:
                sys.exit(str(error))
            tests = f", {len(fitting)} tests" if fitting else ""
            print(f"{', '.join(names)}: {len(texts)} goals{tests}")


async def _cases(
    settings: Settings, args: argparse.Namespace, folder: Path
) -> tuple[dict[str, evals.Case], list[Goal]]:
    """Those in the folder, with what was changed in the web application, and the goals of loop
    itself. If someone names another folder, only what is in that one."""
    if args.folder:
        return evals.load(folder, args.names), []
    try:
        async with open_pool(settings.database_url) as pool:
            found, goals = await Cases(pool, folder).all(None), await Goals(pool).of(None)
    except UndefinedTable:
        return evals.load(folder, args.names), _shipped_goals(folder)
    cases = {
        name: one.case
        for name, one in found.items()
        if not args.names or any(part in name for part in args.names)
    }
    return cases, goals or _shipped_goals(folder)


def _shipped_goals(folder: Path) -> list[Goal]:
    """Those that loop's own cases rely on, for as long as nobody gave loop goals."""
    return [Goal(uuid4(), text, ITSELF, None) for text in evals.load_goals(folder)["loop"]]


async def run_evals(settings: Settings, args: argparse.Namespace) -> None:
    folder, began = args.folder or scores.folder(), datetime.now(UTC)
    settings = settings.model_copy(update={"model": args.model or settings.model})
    judge = settings.model_copy(update={"model": args.judge or settings.model})
    person = settings.model_copy(update={"model": args.person or settings.model})
    found = defaultdict(list)

    def tell(result: evals.Result, _: evals.Costs) -> None:
        verdict = "void" if result.void else "FAIL" if result.problems else "pass"
        goals = [answer.met for _, answer in result.verdicts if answer.met is not None]
        met = f" ({goals.count(True)} of {len(goals)} goals met)" if goals else ""
        print(f"{verdict} {result.name}{met}", flush=True)
        for problem in result.problems:
            print(f"      - {problem}")
        for goal, answer in result.verdicts:
            if answer.met is None:
                # Always shown, as a pass says less with these in it.
                print(f"      ? Untested: {goal} ({answer.reason or 'it never came up'})")
            elif answer.met and args.show:
                print(f"      + {goal} ({answer.reason or 'yes'})")
        if result.text and (result.problems or args.show):
            print("      " + result.text.replace("\n", "\n      "))

    try:
        cases, goals = await _cases(settings, args, folder)
        if not cases:
            sys.exit(f"No cases in {folder} to run.")
        for used in (settings, judge, person):
            used.price()
        async with evals.alone(settings.database_url) as is_alone:
            if not is_alone:
                sys.exit("Other tests are running now. Try again once they are over.")
            results, costs = await evals.evaluate(
                *(cases, settings, judge, make_model, args.max_usd, args.repeat, tell, person),
                goals=goals,
            )
    except (evals.BadCase, ValueError) as error:
        sys.exit(str(error))
    for result in results:
        tries = found[result.name]
        if not result.void:
            tries.append(not result.problems)
    # A case that was void each time has shown nothing, so it has not passed.
    passed = sum(bool(tries) and all(tries) for tries in found.values())
    void = sum(result.void for result in results)
    used = settings.model, judge.model, person.model
    try:
        async with open_pool(settings.database_url) as pool:
            await scores.Scores(pool).keep(cases, results, costs, began, used)
    except UndefinedTable:
        print('Not kept for the web application. Run "loop-server migrate" first.')
    if args.repeat > 1:
        for name, tries in sorted(found.items()):
            print(f"{sum(tries)} of {len(tries)}  {name}")
    print(f"\n{passed} of {len(found)} cases passed with {settings.model}, for ${costs.total:.2f}.")
    if costs.simulation:
        print(f"${costs.simulation:.2f} of it was for the played people, the judge and stand-ins.")
    if void:
        print(f"{void} void: something else went wrong, not the agent. Run them again.")
    if passed < len(found):
        sys.exit(1)


async def save_eval(settings: Settings, args: argparse.Namespace) -> None:
    expect = evals.Expect(outcome=args.outcome, must=args.must, never=args.never)
    async with open_pool(settings.database_url) as pool:
        try:
            print(await evals.save(RunQueue(pool), args.search, args.learning, args.why, expect))
        except evals.BadCase as error:
            sys.exit(str(error))


async def print_loom_tools(settings: Settings) -> None:
    # The file may be what is missing or out of date, so it is not read.
    if not settings.loom_url:
        sys.exit("Set LOOP_LOOM_URL first.")
    loom = Loom(settings.loom_url, settings.loom_key_file, [])
    print(json.dumps(await loom.current_tools(), indent=1))


async def check_settings(parts: list[str]) -> None:
    problems = [problem for part in parts if (problem := await problem_with(part))]
    print("\n".join(problems) or "The settings work.")
    if problems:
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(prog="loop-server")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="create or update the database tables")
    api = commands.add_parser("api", help="serve the HTTP API")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8000)
    ui = commands.add_parser("ui", help="serve the web application")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=8001)
    commands.add_parser("worker", help="run agents from the queue")
    commands.add_parser("slack", help="connect the agent to Slack")
    commands.add_parser("email", help="watch the connected inboxes and save reply drafts")
    commands.add_parser("github", help="watch GitHub for new pull requests")
    report = commands.add_parser("email-report", help="show how many drafts were sent as written")
    report.add_argument("--days", type=int, default=7)
    usage = commands.add_parser("usage", help="show what the model cost and how much was cached")
    usage.add_argument("--days", type=int, default=7)
    signin = commands.add_parser("gmail-login", help="sign in to Gmail and get its token")
    signin.add_argument("--host", default="127.0.0.1")
    signin.add_argument("--port", type=int, default=8765)
    signin.add_argument("--person", help="who it is for, if their address is not the inbox")
    check = commands.add_parser("check", help="try out the settings of the parts you use")
    check.add_argument("parts", nargs="+", choices=WATCHED)
    notes = commands.add_parser("memory", help="show, add, remove or restore what it remembers")
    notes.add_argument("change", nargs="?", choices=["add", "remove", "restore"])
    notes.add_argument("values", nargs="*", help="the notes to add, or their numbers")
    notes.add_argument("--owner", help="whose notes; by default the one connected inbox")
    notes.add_argument("--all", action="store_true", help="show removed notes too")
    keys = commands.add_parser("loom-key", help="make the key that tells Loom who is asking")
    keys.add_argument("private", type=Path, help="where loop finds it, as LOOP_LOOM_KEY_FILE")
    keys.add_argument("public", type=Path, help="where Loom finds what to check it with")
    commands.add_parser("loom-tools", help="print Loom's tools, for the file LOOP_LOOM_TOOLS")
    roles = commands.add_parser("roles", help="show or change who may add agents")
    roles.add_argument("email", nargs="?", help="the address of their Slack account")
    roles.add_argument("role", nargs="?", choices=ROLES)
    aims = commands.add_parser("goals", help="give agents the goals and tests that come with loop")
    aims.add_argument("email", help="who switches them on, for the agents that they may change")
    run = commands.add_parser("eval", help="score the agents on the cases in evals/")
    run.add_argument("names", nargs="*", help="only cases with one of these in their name")
    run.add_argument("--repeat", type=int, default=1, help="run each case this many times")
    run.add_argument("--model", help="try another model than LOOP_MODEL")
    run.add_argument("--judge", help="the model that checks the answers; by default the same")
    run.add_argument("--person", help="the model that plays people; by default the same")
    run.add_argument("--max-usd", type=Decimal, default=Decimal(2), help="stop at this cost")
    run.add_argument("--show", action="store_true", help="show the answers that passed too")
    run.add_argument("--folder", type=Path, help="where the cases are")
    save = commands.add_parser("eval-save", help="print a case made from something it did")
    save.add_argument("search", help="words from the email's subject, owner/repo#1, or a run id")
    save.add_argument("--why", required=True, help="what went wrong")
    save.add_argument("--must", action="append", default=[], help="what a good answer does")
    save.add_argument("--never", action="append", default=[], help="text that may not appear")
    save.add_argument("--outcome", choices=[o for pair in evals.OUTCOMES.values() for o in pair])
    save.add_argument("--learning", action="store_true", help="what it learned from your edit")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.command == "migrate":
        asyncio.run(migrate(Settings().database_url))
    elif args.command == "api":
        # Someone who follows a run would otherwise hold up a restart until the run is over.
        app = create_app(ApiSettings())
        uvicorn.run(app, host=args.host, port=args.port, timeout_graceful_shutdown=5)
    elif args.command == "ui":
        uvicorn.run(create_ui(UiSettings()), host=args.host, port=args.port)
    elif args.command == "slack":
        asyncio.run(serve_slack(SlackSettings()))
    elif args.command == "email":
        asyncio.run(watch_email(EmailSettings()))
    elif args.command == "github":
        asyncio.run(watch_github(GitHubSettings()))
    elif args.command == "email-report":
        asyncio.run(report_email(Settings(), args.days))
    elif args.command == "usage":
        asyncio.run(report_usage(Settings(), args.days))
    elif args.command == "gmail-login":
        asyncio.run(login_gmail(args.host, args.port, args.person))
    elif args.command == "roles":
        asyncio.run(change_roles(Settings(), args.email, args.role))
    elif args.command == "goals":
        asyncio.run(add_goals(Settings(), args.email))
    elif args.command == "eval":
        # The agents' own log would bury the results.
        logging.getLogger().setLevel(logging.CRITICAL)
        asyncio.run(run_evals(Settings(), args))
    elif args.command == "eval-save":
        asyncio.run(save_eval(Settings(), args))
    elif args.command == "loom-key":
        write_keys(args.private, args.public)
    elif args.command == "loom-tools":
        asyncio.run(print_loom_tools(Settings()))
    elif args.command == "check":
        asyncio.run(check_settings(args.parts))
    elif args.command == "memory":
        asyncio.run(change_memory(Settings(), args))
    else:
        asyncio.run(run_worker(Settings()))
