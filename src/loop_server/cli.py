"""Command line: loop-server migrate | api | worker."""

import argparse
import asyncio
import logging
import signal

import uvicorn
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from loop_server.agent import build_agent, make_model
from loop_server.api import create_app
from loop_server.config import ApiSettings, Settings
from loop_server.db import RunQueue, migrate, open_pool
from loop_server.worker import Worker


async def run_worker(settings: Settings) -> None:
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    async with open_pool(settings.database_url, settings.concurrency + 4) as pool:
        queue = RunQueue(pool)
        agent = build_agent(make_model(settings), AsyncPostgresSaver(pool), queue)
        await Worker(queue, agent, settings).serve(stop)


def main() -> None:
    parser = argparse.ArgumentParser(prog="loop-server")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="create or update the database tables")
    api = commands.add_parser("api", help="serve the HTTP API")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8000)
    commands.add_parser("worker", help="run agents from the queue")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.command == "migrate":
        asyncio.run(migrate(Settings().database_url))
    elif args.command == "api":
        uvicorn.run(create_app(ApiSettings()), host=args.host, port=args.port)
    else:
        asyncio.run(run_worker(Settings()))
