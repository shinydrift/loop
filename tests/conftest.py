import os

import psycopg
import pytest
import pytest_asyncio
from scripted import SCRIPTED

from loop_server.config import Settings
from loop_server.db import RunQueue, add_github, migrate, open_pool

# Tests empty this database, so it has its own variable and must be named *_test.
DATABASE_URL = os.environ.get(
    "LOOP_TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/loop_test"
)


@pytest.fixture
def database_url() -> str:
    name = psycopg.conninfo.conninfo_to_dict(DATABASE_URL)["dbname"]
    assert name.endswith("_test"), f"refusing to empty database {name!r}"
    return DATABASE_URL


@pytest_asyncio.fixture
async def queue(database_url):
    await migrate(database_url)
    async with open_pool(database_url) as pool:
        async with pool.connection() as conn:
            await conn.execute(
                "truncate runs, given_files, sent_files, live_answers, threads, actions, "
                "suggestions, findings, eval_runs, eval_results, eval_cases, eval_ratings, "
                "work_items, work_events, loom_places, loom_edits, "
                "bad_answers, goals, goal_checks, agent_goals, health_limits, "
                "run_events, schedules, notes, emails, mailboxes, "
                "slack_conversations, slack_channels, pull_requests, repositories, roles, "
                "visits, api_keys, leavers, custom_agents, custom_agent_versions, "
                "agent_offers, skill_versions, "
                "assistant_versions, limit_versions, model_versions, sign_ins, "
                "sign_in_links, plugins, plugin_uploads, "
                "connections, connection_tools, tool_modes, "
                "checkpoints, checkpoint_blobs, checkpoint_writes"
            )
            # As on every server.
            await add_github(conn)
            # As on a server where people connected an inbox before there were plugins.
            for mail in ("gmail", "outlook"):
                await conn.execute(
                    "insert into plugins (id, name, mail, installed_by) "
                    "values (gen_random_uuid(), %s, %s, 'loop')",
                    (mail, mail),
                )
        yield RunQueue(pool)


@pytest.fixture
def settings(database_url) -> Settings:
    return Settings(database_url=database_url, lease_seconds=2, poll_seconds=0.05, **SCRIPTED)
