"""Which part of loop checks a change that somebody asks for, and shows what it would do."""

from typing import Any

from loop_server import offers
from loop_server.admin import ACCESS, Admin
from loop_server.connection_admin import CHANGES as CONNECTION_CHANGES
from loop_server.connection_admin import ConnectionAdmin
from loop_server.custom import ACCESS as AGENT_CHANGES
from loop_server.custom import By, CustomAgents
from loop_server.manage import Manage
from loop_server.offers import Offers
from loop_server.plugin_admin import CHANGES as PLUGIN_CHANGES
from loop_server.plugin_admin import PluginAdmin
from loop_server.tuning import CHANGES as TUNING_CHANGES
from loop_server.tuning import TuningAdmin


class Rules:
    """What the assistant's guard asks before it puts a change to a person."""

    def __init__(
        self,
        agents: CustomAgents,
        admin: Admin | None = None,
        connecting: ConnectionAdmin | None = None,
        tuning: TuningAdmin | None = None,
        plugging: PluginAdmin | None = None,
    ) -> None:
        self.agents = agents
        self.plugging = plugging
        self.tuning = tuning
        self.connecting = connecting
        self.manage = Manage(agents)
        self.offers = Offers(agents)
        self.admin = admin

    async def refusal(self, by: By, tool_name: str, args: dict[str, Any]) -> str | None:
        if tool_name == "change_agent":
            return await self.manage.refusal(by, args)
        if tool_name in offers.ACCESS:
            return await self.offers.refusal(by, tool_name, args)
        if tool_name in CONNECTION_CHANGES:
            return await self.connecting.refusal(by, tool_name, args)
        if tool_name in PLUGIN_CHANGES:
            return await self.plugging.refusal(by, tool_name, args)
        if tool_name in TUNING_CHANGES:
            return await self.tuning.refusal(by, tool_name, args)
        if tool_name in ACCESS:
            return await self.admin.refusal(by, tool_name, args)
        if tool_name in AGENT_CHANGES:
            return await self.agents.refusal(by, tool_name, args)
        # A tool that asks because an admin wants it to, such as run_python.
        return None

    async def preview(self, by: By, tool_name: str, args: dict[str, Any]) -> dict[str, Any] | None:
        if tool_name == "change_agent":
            return await self.manage.preview(by, args)
        if tool_name in offers.ACCESS:
            return await self.offers.preview(by, tool_name, args)
        if tool_name in CONNECTION_CHANGES:
            return await self.connecting.preview(by, tool_name, args)
        if tool_name in PLUGIN_CHANGES:
            return await self.plugging.preview(by, tool_name, args)
        if tool_name in TUNING_CHANGES:
            return await self.tuning.preview(by, tool_name, args)
        if tool_name in ACCESS:
            return await self.admin.preview(by, tool_name, args)
        return await self.agents.preview(by, tool_name, args)
