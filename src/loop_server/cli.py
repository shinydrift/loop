"""The parts of the loop-server command. supervise.py starts them."""

import argparse
import asyncio
import logging
import signal
import sys

import aiohttp
import uvicorn
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from loop_server import email, memory, pulls
from loop_server.agent import build_agent, make_tools
from loop_server.api import create_app
from loop_server.check import problem_with
from loop_server.config import (
    ApiSettings,
    GitHubSettings,
    GmailClientSettings,
    GmailSettings,
    Settings,
    SlackSettings,
)
from loop_server.db import RunQueue, migrate, open_pool
from loop_server.gmail import Gmail, login
from loop_server.memory import BadNote, Memory
from loop_server.models import make_model
from loop_server.slack import run_slack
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
        tools = make_tools(pool)
        model, saver = make_model(settings), AsyncPostgresSaver(pool)
        agent = build_agent(model, saver, queue, tools)
        others = {
            email.AGENT: build_agent(
                model, saver, queue, email.email_tools(queue), email.ACCESS, email.INSTRUCTIONS
            ),
            pulls.AGENT: build_agent(model, saver, queue, [], {}, pulls.INSTRUCTIONS),
        }
        for name, access, instructions in (
            (memory.LEARNER, memory.LEARN_ACCESS, memory.LEARN_INSTRUCTIONS),
            (memory.TIDIER, memory.TIDY_ACCESS, memory.TIDY_INSTRUCTIONS),
        ):
            its_tools = [tool for tool in memory.note_tools(Memory(pool)) if tool.name in access]
            others[name] = build_agent(model, saver, queue, its_tools, access, instructions)
        await Worker(queue, agent, settings, others).serve(stop)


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
        github = pulls.GitHub(session, settings.github_token.get_secret_value())
        watcher = pulls.PullRequestWatcher(RunQueue(pool), github, settings.github_repos)
        await watcher.serve(stop, settings.github_check_seconds)


async def watch_email(settings: GmailSettings) -> None:
    stop = stop_on_signal()
    async with (
        open_pool(settings.database_url) as pool,
        aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=60)) as session,
    ):
        gmail = Gmail(session, settings)
        await gmail.connect()
        watcher = email.EmailWatcher(RunQueue(pool), gmail)
        await watcher.serve(stop, settings.email_check_seconds, settings.poll_seconds)


async def report_email(settings: Settings, days: int) -> None:
    async with open_pool(settings.database_url) as pool:
        print(await email.report(RunQueue(pool), days))


async def login_gmail(host: str, port: int) -> None:
    token = await login(GmailClientSettings(), host, port)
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
                sys.exit("Say whose notes with --owner: an inbox address, a Slack user id or api.")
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
    commands.add_parser("worker", help="run agents from the queue")
    commands.add_parser("slack", help="connect the agent to Slack")
    commands.add_parser("email", help="watch the Gmail inbox and save reply drafts")
    commands.add_parser("github", help="watch GitHub for new pull requests")
    report = commands.add_parser("email-report", help="show how many drafts were sent as written")
    report.add_argument("--days", type=int, default=7)
    signin = commands.add_parser("gmail-login", help="sign in to Gmail and get its token")
    signin.add_argument("--host", default="127.0.0.1")
    signin.add_argument("--port", type=int, default=8765)
    check = commands.add_parser("check", help="try out the settings of the parts you use")
    check.add_argument("parts", nargs="+", choices=["api", "worker", "slack", "email", "github"])
    notes = commands.add_parser("memory", help="show, add, remove or restore what it remembers")
    notes.add_argument("change", nargs="?", choices=["add", "remove", "restore"])
    notes.add_argument("values", nargs="*", help="the notes to add, or their numbers")
    notes.add_argument("--owner", help="whose notes; by default the one connected inbox")
    notes.add_argument("--all", action="store_true", help="show removed notes too")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.command == "migrate":
        asyncio.run(migrate(Settings().database_url))
    elif args.command == "api":
        uvicorn.run(create_app(ApiSettings()), host=args.host, port=args.port)
    elif args.command == "slack":
        asyncio.run(serve_slack(SlackSettings()))
    elif args.command == "email":
        asyncio.run(watch_email(GmailSettings()))
    elif args.command == "github":
        asyncio.run(watch_github(GitHubSettings()))
    elif args.command == "email-report":
        asyncio.run(report_email(Settings(), args.days))
    elif args.command == "gmail-login":
        asyncio.run(login_gmail(args.host, args.port))
    elif args.command == "check":
        asyncio.run(check_settings(args.parts))
    elif args.command == "memory":
        asyncio.run(change_memory(Settings(), args))
    else:
        asyncio.run(run_worker(Settings()))
