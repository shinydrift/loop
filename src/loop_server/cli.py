"""Command line: loop-server migrate | api | worker | slack."""

import argparse
import asyncio
import logging
import signal

import uvicorn
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from loop_server import email
from loop_server.agent import build_agent, make_model, make_tools
from loop_server.api import create_app
from loop_server.config import ApiSettings, Settings, SlackSettings
from loop_server.db import RunQueue, migrate, open_pool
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


def main() -> None:
    parser = argparse.ArgumentParser(prog="loop-server")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="create or update the database tables")
    api = commands.add_parser("api", help="serve the HTTP API")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8000)
    commands.add_parser("worker", help="run agents from the queue")
    commands.add_parser("slack", help="connect the agent to Slack")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.command == "migrate":
        asyncio.run(migrate(Settings().database_url))
    elif args.command == "api":
        uvicorn.run(create_app(ApiSettings()), host=args.host, port=args.port)
    elif args.command == "slack":
        asyncio.run(serve_slack(SlackSettings()))
    else:
        asyncio.run(run_worker(Settings()))
