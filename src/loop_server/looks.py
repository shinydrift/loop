"""The icon and the color of each agent, by which people tell them apart on the pages.

What they look like is in web/src/components/agent.tsx, by the same names.
"""

from uuid import UUID

from psycopg import AsyncConnection

ICONS = (
    *("bot", "sparkles", "brain", "message", "mail", "phone", "headset", "users"),
    *("cart", "store", "package", "truck", "utensils", "dollar", "receipt", "chart"),
    *("search", "globe", "book", "file", "pen", "calendar", "bell", "megaphone"),
    *("code", "pull-request", "bug", "database", "wrench", "shield", "scale", "heart"),
)
COLORS = ("gray", "red", "orange", "amber", "green", "teal", "blue", "violet", "pink")

type Look = dict[str, str]


async def looks(conn: AsyncConnection, person: str, is_admin: bool) -> dict[str, Look]:
    """Of the agents whose names this person may see, by name. Left out if nobody chose."""
    cur = await conn.execute(
        "select a.name, a.icon, a.color from custom_agents a where a.removed_at is null "
        "and a.icon is not null and (%s or a.owner = %s or not (select v.watches_inbox "
        "from custom_agent_versions v where v.agent_id = a.id order by v.seq desc limit 1))",
        (is_admin, person),
    )
    return {
        row["name"]: {"icon": row["icon"], "color": row["color"]} for row in await cur.fetchall()
    }


async def set_look(conn: AsyncConnection, agent_id: UUID, icon: str, color: str) -> None:
    await conn.execute(
        "update custom_agents set icon = %s, color = %s where id = %s", (icon, color, agent_id)
    )
