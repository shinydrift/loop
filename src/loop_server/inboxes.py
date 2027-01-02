"""The inboxes that loop watches, whichever service they are at."""

import asyncio
import logging
from collections.abc import Callable

from loop_server.db import RunQueue
from loop_server.email import EmailWatcher, Mailbox
from loop_server.signin import GMAIL, OUTLOOK, SignIns

log = logging.getLogger(__name__)

# The service, the person, and the sign-in: for Gmail its refresh token, and for Outlook when it was
# made, as its token changes by itself. So signing in again starts anew.
Key = tuple[str, str | None, str]


class Inboxes:
    """Watches the inbox in the settings and every one that a person connected."""

    def __init__(
        self,
        queue: RunQueue,
        gmail: Callable[[str], Mailbox] | None,
        sign_ins: SignIns | None,
        fixed: str = "",
        outlook: Callable[[str], Mailbox] | None = None,
    ) -> None:
        """gmail: opens an inbox with its refresh token. outlook: opens that of a person, whose
        sign-in is renewed in the database. None for what is not set up on this server.
        fixed: the refresh token in the settings, if there is one."""
        self.queue = queue
        self.gmail = gmail
        self.outlook = outlook
        self.sign_ins = sign_ins
        self.fixed = fixed

    async def serve(self, stop: asyncio.Event, check_seconds: float, poll_seconds: float) -> None:
        running: dict[Key, tuple[str, asyncio.Event, asyncio.Task]] = {}
        try:
            while not stop.is_set():
                try:
                    wanted = await self._wanted()
                    for key in [key for key in running if key not in wanted]:
                        await self._end(running.pop(key))
                    for key in [key for key in wanted if key not in running]:
                        await self._begin(key, running, check_seconds, poll_seconds)
                except Exception:
                    log.exception("could not look up the inboxes; trying again")
                try:
                    async with asyncio.timeout(check_seconds):
                        await stop.wait()
                except TimeoutError:
                    pass
        finally:
            for watched in running.values():
                watched[1].set()
            await asyncio.gather(*(task for _, _, task in running.values()))

    async def _wanted(self) -> list[Key]:
        found: list[Key] = []
        on = await self.sign_ins.mail_on() if self.sign_ins else set()
        if self.gmail:
            there = await self.sign_ins.inboxes() if GMAIL in on else {}
            found += [(GMAIL, person, token) for person, token in there.items()]
            found += [(GMAIL, None, self.fixed)] if self.fixed else []
        if self.outlook and OUTLOOK in on:
            found += [
                (OUTLOOK, person, str(since))
                for person, since in (await self.sign_ins.connected(OUTLOOK)).items()
            ]
        return found

    async def _begin(self, key: Key, running, check_seconds: float, poll_seconds: float) -> None:
        service, person, token = key
        mailbox = self.outlook(person) if service == OUTLOOK else self.gmail(token)
        try:
            await mailbox.connect()
        except Exception:
            log.exception("could not open the inbox of %s; trying again", person or "the settings")
            return
        if mailbox.address in {address for address, _, _ in running.values()}:
            return  # Connected twice. Two watchers would only do the same work.
        stop = asyncio.Event()
        watcher = EmailWatcher(self.queue, mailbox, person)
        task = asyncio.create_task(watcher.serve(stop, check_seconds, poll_seconds))
        running[key] = (mailbox.address, stop, task)
        log.info("watching the inbox %s", mailbox.address)

    async def _end(self, watched: tuple[str, asyncio.Event, asyncio.Task]) -> None:
        address, stop, task = watched
        stop.set()
        await task
        log.info("no longer watching the inbox %s", address)
