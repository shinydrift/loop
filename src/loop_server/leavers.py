"""What ends when someone may no longer use this: access, role, notes and work in their name."""

from psycopg_pool import AsyncConnectionPool

# Everyone who has something here that would go on without them, or that the next person with their
# address would get. An inbox that is not in Slack has notes too, but nobody ever wrote from it.
_PEOPLE = """
    select person from sign_ins
    union select person from roles
    union select person from visits
    union select person from api_keys
    union select requested_by from schedules where ended_at is null and requested_by is not null
    union select coalesce(v.runs_as, v.saved_by)
        from custom_agents a join custom_agent_versions v on v.agent_id = a.id
        where a.next_at is not null and a.removed_at is null
          and v.seq = (select max(seq) from custom_agent_versions where agent_id = a.id)
    union select person from suggestions where status in ('waiting', 'approved')
    union select n.owner from notes n where n.removed_at is null and exists (
        select 1 from runs r join slack_conversations c on c.thread_id = r.thread_id
        where r.requested_by = n.owner)
"""


async def people(pool: AsyncConnectionPool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute(f"select person from ({_PEOPLE}) found order by person")
        return [row["person"] for row in await cur.fetchall()]


async def is_back(pool: AsyncConnectionPool, person: str) -> None:
    """Let them sign in again. What ended stays ended."""
    async with pool.connection() as conn:
        await conn.execute("delete from leavers where person = %s", (person,))


async def end_all(pool: AsyncConnectionPool, person: str) -> None:
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "insert into leavers (person) values (%s) on conflict do nothing", (person,)
        )
        await conn.execute("delete from sign_ins where person = %s", (person,))
        # Only they could see it, and only their email started it.
        await conn.execute(
            "update custom_agents a set removed_at = now() where a.owner = %s "
            "and a.removed_at is null and (select v.watches_inbox from custom_agent_versions v "
            "where v.agent_id = a.id order by v.seq desc limit 1)",
            (person,),
        )
        await conn.execute("delete from sign_in_links where person = %s", (person,))
        await conn.execute("delete from visits where person = %s", (person,))
        await conn.execute("delete from api_keys where person = %s", (person,))
        await conn.execute("delete from roles where person = %s", (person,))
        await conn.execute(
            "update schedules set ended_at = now() where requested_by = %s and ended_at is null",
            (person,),
        )
        # Others can still use their agents. Only what runs in their name stops.
        await conn.execute(
            """
            update custom_agents a set next_at = null, trouble_told = false,
                trouble = %s || ' may no longer use me, so it does not run by itself now. Someone '
                             || 'who may change it can save it again.'
            where a.next_at is not null and a.removed_at is null and %s = (
                select coalesce(runs_as, saved_by) from custom_agent_versions where agent_id = a.id
                order by seq desc limit 1)
            """,
            (person, person),
        )
        await conn.execute(
            "update suggestions set status = 'expired', is_shown = true "
            "where person = %s and status in ('waiting', 'approved')",
            (person,),
        )
        # "loop-server memory restore" brings them back.
        await conn.execute(
            "update notes set removed_at = now() where owner = %s and removed_at is null", (person,)
        )
