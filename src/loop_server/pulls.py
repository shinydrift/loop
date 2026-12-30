"""Watches GitHub for new pull requests, and starts a run that summarises each one.

It asks GitHub every minute, so it needs no public address. slack.py posts what the agent writes.
Unless an admin gave it tools, a pull request that tricks it can at worst cause a bad summary.
"""

import asyncio
import json
import logging
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import Any
from uuid import UUID, uuid4

import aiohttp
from psycopg_pool import AsyncConnectionPool

from loop_server.custom import CustomAgent, CustomAgents
from loop_server.db import RunQueue, clean, insert_run, note_outside_text
from loop_server.signin import NotConnected, SignIns

log = logging.getLogger(__name__)

# The agent without anyone's wishes, for scoring, and for summaries from before the one in the
# settings was an agent like the others. People can still ask about those in Slack.
# What runs from before every agent had versions say, and the cases for scoring.
AGENT = "pull_requests"
# What holds for every agent that a new pull request starts. Its job comes after that.
INSTRUCTIONS = (files("loop_server") / "pulls_instructions.md").read_text()
# For one that has a schedule as well. The rules above hold for that too.
SCHEDULED = """

You also run on a schedule. A first message that says only "Scheduled run." is such a run: there is
no pull request then, and nobody asked just now. Do the job as described, and reply with the
result."""
# An example of a job, for scoring and to begin with.
JOB = (files("loop_server") / "pulls_job.md").read_text()

API = "https://api.github.com"
PAGE = 100
MAX_FILE_PAGES = 3

MAX_DESCRIPTION = 10_000
MAX_PATCH = 10_000
MAX_CHANGES = 80_000

# Look back a little further each time, in case GitHub lists a change late.
OVERLAP = timedelta(minutes=5)


class GitHubError(Exception):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(f"GitHub answered {status}: {text[:500]}")
        self.status = status


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    author: str
    description: str
    into: str
    draft: bool
    state: str  # "open", "merged" or "closed"
    updated_at: datetime


class GitHub:
    """Reads pull requests. It has no code that changes anything."""

    def __init__(self, session: aiohttp.ClientSession, token: str, api: str = API) -> None:
        self.session = session
        self.token = token
        self.api = api

    async def newest(self, repository: str) -> PullRequest | None:
        query = {"state": "all", "sort": "created", "direction": "desc", "per_page": "1"}
        found = await self._get(f"repos/{repository}/pulls", query)
        return read(found[0]) if found else None

    async def changed_since(self, repository: str, since: datetime) -> list[PullRequest]:
        pulls: dict[int, PullRequest] = {}
        page = 1
        while True:
            query = {"state": "all", "sort": "updated", "direction": "desc"}
            query |= {"per_page": str(PAGE), "page": str(page)}
            found = [read(item) for item in await self._get(f"repos/{repository}/pulls", query)]
            pulls |= {pull.number: pull for pull in found if pull.updated_at >= since}
            if len(found) < PAGE or found[-1].updated_at < since:
                return sorted(pulls.values(), key=lambda pull: pull.number)
            page += 1

    async def files(self, repository: str, number: int) -> tuple[list[dict[str, Any]], bool]:
        """The changed files, and whether these are all of them."""
        found: list[dict[str, Any]] = []
        for page in range(1, MAX_FILE_PAGES + 1):
            query = {"per_page": str(PAGE), "page": str(page)}
            part = await self._get(f"repos/{repository}/pulls/{number}/files", query)
            found += part
            if len(part) < PAGE:
                return found, True
        return found, False

    async def _get(self, path: str, query: dict[str, str]) -> Any:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
        }
        async with self.session.get(f"{self.api}/{path}", params=query, headers=headers) as answer:
            if answer.status >= 400:
                raise GitHubError(answer.status, await answer.text())
            return await answer.json()


def read(item: dict[str, Any]) -> PullRequest:
    return PullRequest(
        number=item["number"],
        title=item["title"],
        # Empty for an account that was deleted.
        author=(item["user"] or {}).get("login", "ghost"),
        description=item["body"] or "",
        into=item["base"]["ref"],
        draft=item["draft"],
        state="merged" if item["merged_at"] else item["state"],
        updated_at=datetime.fromisoformat(item["updated_at"]),
    )


def prompt(
    repository: str, pull: PullRequest, changed: Sequence[dict[str, Any]], complete: bool
) -> str:
    left = MAX_CHANGES
    cut = not complete or len(pull.description) > MAX_DESCRIPTION
    changes = []
    for file in changed:
        # GitHub sends no patch for a binary or a very large file.
        patch = file.get("patch")
        shown = (patch or "")[: min(MAX_PATCH, left)]
        left -= len(shown)
        cut = cut or patch is None or len(shown) < len(patch)
        changes.append(
            {
                "file": file["filename"],
                "status": file["status"],
                "lines": f"+{file['additions']} -{file['deletions']}",
                "patch": shown,
            }
        )
    # As JSON, text in the pull request cannot pretend to be the end of it.
    content = {
        "repository": repository,
        "number": pull.number,
        "title": pull.title,
        "author": pull.author,
        "into_branch": pull.into,
        "state": pull.state,
        "description": pull.description[:MAX_DESCRIPTION],
        "changes": changes,
    }
    if cut:
        content["note"] = "Parts of this were too long, or not text, and were left out."
    return f"New pull request:\n{json.dumps(content, ensure_ascii=False, indent=1)}"


class Watching:
    """Checks for every agent that watches repositories."""

    def __init__(
        self, queue: RunQueue, connect: Callable[[str], GitHub], sign_ins: SignIns
    ) -> None:
        self.queue = queue
        self.connect = connect
        self.sign_ins = sign_ins
        self.agents = CustomAgents(queue.pool)

    async def serve(self, stop: asyncio.Event, check_seconds: float) -> None:
        while not stop.is_set():
            try:
                await self.check()
            except Exception:
                log.exception("could not check for pull requests; trying again")
            try:
                async with asyncio.timeout(check_seconds):
                    await stop.wait()
            except TimeoutError:
                pass

    async def check(self) -> None:
        for agent in await self.agents.watching():
            try:
                await self.agents.set_trouble(agent, await self._check_for(agent))
            except Exception:
                log.exception("could not check for agent %s; trying again", agent.name)

    async def _check_for(self, agent: CustomAgent) -> str | None:
        """Take what is new for one agent. Returns why it cannot, if a person has to act."""
        if agent.waits_for:
            return None
        # They approved this version, with its repositories and where the answers go.
        person = agent.runner
        try:
            github = self.connect(await self.sign_ins.token(person))
        except NotConnected:
            return f'{person} has no working GitHub sign-in. Sending me "connect github" fixes it.'
        watcher = PullRequestWatcher(self.queue, github, agent)
        problems = []
        for repository in agent.watches:
            try:
                await watcher.take_new(repository)
            except GitHubError as error:
                if error.status not in (401, 403, 404) or "rate limit" in str(error).lower():
                    raise
                problems.append(repository)
        if problems:
            return (
                f"GitHub does not let me read {', '.join(problems)} with the access of {person}. "
                "The GitHub App may not be installed there."
            )
        return None


async def began_with_one(pool: AsyncConnectionPool, thread_id: UUID) -> bool:
    """Whether a conversation is about a pull request, so that it holds a stranger's text."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select 1 from pull_requests p join runs r on r.id = p.run_id where r.thread_id = %s",
            (thread_id,),
        )
        return await cur.fetchone() is not None


class PullRequestWatcher:
    """Takes new pull requests for one agent."""

    def __init__(self, queue: RunQueue, github: GitHub, agent: CustomAgent) -> None:
        self.queue = queue
        self.github = github
        self.agent = agent
        # Whose access it uses, if it has tools. Without any, its runs are nobody's.
        self.person = agent.runner if agent.tools else None

    async def take_new(self, repository: str) -> int:
        """Queue a run for each new pull request, once it is no longer a draft. Says how many."""
        async with self.queue.pool.connection() as conn:
            cur = await conn.execute(
                "select first_number, seen_at from repositories where name = %s and agent_id = %s",
                (repository, self.agent.id),
            )
            seen = await cur.fetchone()
            cur = await conn.execute(
                "select number from pull_requests where repository = %s and agent_id = %s",
                (repository, self.agent.id),
            )
            taken = {row["number"] for row in await cur.fetchall()}
        if seen is None:
            await self._begin(repository)
            return 0
        pulls = await self.github.changed_since(repository, seen["seen_at"] - OVERLAP)
        new = [
            pull
            for pull in pulls
            if pull.number > seen["first_number"]
            and pull.number not in taken
            and not pull.draft
            and pull.state != "closed"
        ]
        for pull in new:
            await self._take(repository, pull)
        if pulls:
            # Last, so that one missed because of a crash is found again.
            async with self.queue.pool.connection() as conn:
                await conn.execute(
                    "update repositories set seen_at = greatest(seen_at, %s) "
                    "where name = %s and agent_id = %s",
                    (max(pull.updated_at for pull in pulls), repository, self.agent.id),
                )
        return len(new)

    async def _begin(self, repository: str) -> None:
        newest = await self.github.newest(repository)
        number = newest.number if newest else 0
        seen_at = newest.updated_at if newest else datetime(1970, 1, 1, tzinfo=UTC)
        async with self.queue.pool.connection() as conn:
            await conn.execute(
                "insert into repositories (name, first_number, seen_at, agent_id) "
                "values (%s, %s, %s, %s) on conflict do nothing",
                (repository, number, seen_at, self.agent.id),
            )
        log.info("watching %s for pull requests after number %s", repository, number)

    async def _take(self, repository: str, pull: PullRequest) -> None:
        changed, complete = await self.github.files(repository, pull.number)
        message = prompt(repository, pull, changed, complete)
        async with self.queue.pool.connection() as conn, conn.transaction():
            thread_id = uuid4()
            key = f"pull:{repository}#{pull.number}:{self.agent.id}"
            run = await insert_run(conn, thread_id, message, key, self.person, agent=self.agent.key)
            if run is None:  # Another watcher was first.
                await conn.execute("delete from threads where id = %s", (thread_id,))
                return
            await note_outside_text(conn, run.id)
            await conn.execute(
                "insert into pull_requests "
                "(id, repository, number, title, author, run_id, agent_id) "
                "values (%s, %s, %s, %s, %s, %s, %s)",
                (
                    uuid4(),
                    repository,
                    pull.number,
                    clean(pull.title),
                    pull.author,
                    run.id,
                    self.agent.id,
                ),
            )


def heading(repository: str, number: int, title: str, author: str) -> str:
    """The line above a summary. Its link is the only one, and comes from here."""
    title = " ".join(re.sub(r"[\[\]<>`*_~|\\]", " ", without_links(title)).split())[:200]
    link = f"https://github.com/{repository}/pull/{number}"
    return f"**New pull request: [{repository} #{number}]({link})**\n{title} (by {author})"


# Around an address that stays, while the rest is changed. No text has this character.
KEPT = "\x00"
# What can follow an address without being part of it.
ENDS = ").,;:!?'\"*_`]}"


def only_safe_links(
    text: str, sites: Collection[str] = (), found_links: Collection[str] = ()
) -> str:
    """Text by an agent that read what others wrote. They could have it put something private into
    an address, for a click to send. So only links to GitHub and to the sites that an admin named
    stay, and show where they lead.

    found_links: addresses that a search gave word for word. Nobody can have put anything into them
    since, so they stay too.
    """
    whole = {link.rstrip("/") for link in found_links}
    text = text.replace(KEPT, "")
    allowed = "|".join(re.escape(site) for site in ("github.com", *sites))

    def check(found: re.Match) -> str:
        # The longest one that was found, as an address can end like a sentence does.
        end = len(found[0])
        while whole and end:
            if found[0][:end].rstrip("/") in whole:
                return KEPT + found[0][:end] + KEPT + found[0][end:]
            if found[0][end - 1] not in ENDS:
                break
            end -= 1
        link = found[0].rstrip(ENDS)
        # Without a query, as that can fill in a form there.
        kept = re.fullmatch(rf"https://({allowed})(/[\w./%#@~+-]*)?", link, re.A)
        return (KEPT + link + KEPT if kept else "(link removed)") + found[0][len(link) :]

    # Takes "[text](address)" and "[text]: address" apart, so that no address is behind a text.
    text = re.sub(r"\](?=[(:\[])", "] ", text)
    text = re.sub(r"(?i)(?:[a-z][a-z0-9+.-]*://|mailto:|www\.)[^\s<>|]+", check, text)
    # Slack may make links of bare names too. An invisible space stops that. Not in code, which it
    # leaves alone and people copy.
    parts = re.split(rf"(```.*?```|`[^`\n]+`|{KEPT}[^{KEPT}]*{KEPT})", text, flags=re.S)
    name = r"(?i)(?<![\w/.@-])((?:[\w-]+\.)+)(?=[a-z]{2,})"
    parts[::2] = [re.sub(name, lambda m: f"{m[1]}\u200b", part) for part in parts[::2]]
    return "".join(parts).replace(KEPT, "")


def without_links(text: str) -> str:
    """Text that strangers had a hand in, without links and mentions that could mislead."""
    text = re.sub(r"\]\s?\([^)]*\)", "]", text)
    text = re.sub(r"^\s*\[[^\]\n]+\]:.*$", "", text, flags=re.M)
    text = re.sub(r"(?i)\b(?:[a-z][a-z0-9+.-]*://|mailto:|www\.)[^\s>|]+", "(link removed)", text)
    return re.sub(r"<(?=[@#!])", "<\u200b", text)
