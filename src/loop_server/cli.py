"""Command line: loop-server migrate | api | worker | slack | email | email-report | gmail-login."""

import argparse
import asyncio
import logging
import signal

import aiohttp
import uvicorn
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from loop_server import email
from loop_server.agent import build_agent, make_tools
from loop_server.api import create_app
from loop_server.config import (
    ApiSettings,
    GmailClientSettings,
    GmailSettings,
    Settings,
    SlackSettings,
)
from loop_server.db import RunQueue, migrate, open_pool
from loop_server.gmail import Gmail, login
from loop_server.models import make_model
from loop_server.schedules import Schedules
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
        tools = make_tools(Schedules(pool))
        model, saver = make_model(settings), AsyncPostgresSaver(pool)
        agent = build_agent(model, saver, queue, tools)
        email_agent = build_agent(
            model, saver, queue, email.email_tools(queue), email.ACCESS, email.INSTRUCTIONS
        )
        await Worker(queue, agent, settings, email_agent).serve(stop)


async def serve_slack(settings: SlackSettings) -> None:
    stop = stop_on_signal()
    async with open_pool(settings.database_url) as pool:
        await run_slack(RunQueue(pool), settings, stop)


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
    report = commands.add_parser("email-report", help="show how many drafts were sent as written")
    report.add_argument("--days", type=int, default=7)
    signin = commands.add_parser("gmail-login", help="sign in to Gmail and get its token")
    signin.add_argument("--host", default="127.0.0.1")
    signin.add_argument("--port", type=int, default=8765)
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
    elif args.command == "email-report":
        asyncio.run(report_email(Settings(), args.days))
    elif args.command == "gmail-login":
        asyncio.run(login_gmail(args.host, args.port))
    else:
        asyncio.run(run_worker(Settings()))
