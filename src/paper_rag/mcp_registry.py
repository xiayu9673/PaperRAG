"""Prevent misspelled connection probes from becoming ordinary data requests."""

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError


class KnowledgeServer(MCPServer):
    async def call_tool(self, name, arguments, context=None):
        # The SDK otherwise discards unknown keys before calling the handler.
        # In particular connectionOnly=true must NOT turn into kb_status().
        if name == "kb_status" and arguments:
            tool = self._tool_manager.get_tool(name)
            if tool is not None and set(arguments) - tool.parameters["properties"].keys():
                raise ToolError("状态查询的参数不正确。仅检查连接请单独传 connection_only=true。")
        return await super().call_tool(name, arguments, context)
