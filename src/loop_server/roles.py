"""Who may do what. Checked in code, for the person a run works for."""

from typing import Literal, get_args

from psycopg_pool import AsyncConnectionPool

# Members can use every agent. Builders can also add agents, and change their own. Admins can
# change every agent, and give roles.
Role = Literal["admin", "builder", "member"]
ROLES: tuple[Role, ...] = get_args(Role)


class Roles:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def of(self, user_id: str | None) -> Role:
        async with self.pool.connection() as conn:
            cur = await conn.execute("select role from roles where user_id = %s", (user_id,))
            row = await cur.fetchone()
            return row["role"] if row else "member"

    async def all(self) -> dict[str, Role]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("select user_id, role from roles order by role, user_id")
            return {row["user_id"]: row["role"] for row in await cur.fetchall()}

    async def give(self, user_id: str, role: Role, given_by: str) -> None:
        async with self.pool.connection() as conn:
            if role == "member":
                await conn.execute("delete from roles where user_id = %s", (user_id,))
                return
            await conn.execute(
                """
                insert into roles (user_id, role, given_by) values (%s, %s, %s)
                on conflict (user_id) do update
                set role = excluded.role, given_by = excluded.given_by, created_at = now()
                """,
                (user_id, role, given_by),
            )
