"""The service's boundary with the Python MCP SDK."""

from mcp.server.mcpserver import Context as Context, MCPServer
from mcp.server.streamable_http_manager import HANDSHAKE_PROTOCOL_VERSIONS
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, TextContent

from service.sse.empty_optionals import without_empty_optionals
from service.sse.http_protocol import MAX_BODY, ProtocolGuard


def error_result(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type='text', text=text)], is_error=True)


def registered_tool(server, name):
    return server._tool_manager.get_tool(name)


class ToolServer(MCPServer):
    def __init__(self, name):
        # The tool list is fixed while the service runs. Announced change notices would only make each client hold a
        # `subscriptions/listen` request open, which a restart or outage then breaks.
        super().__init__(name, subscriptions=False)

    async def call_tool(self, name, arguments, context=None):
        tool = registered_tool(self, name)
        if tool is not None:
            arguments = without_empty_optionals(arguments, tool.parameters)
        return await super().call_tool(name, arguments, context)

    def mount(self, app, prefix):
        # CrossSiteBrowserMiddleware already checks Host and Origin, including non-loopback hosts.
        transport = self.streamable_http_app(
            streamable_http_path='/http', stateless_http=True, json_response=True,
            max_request_body_size=MAX_BODY,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        app.mount(prefix, ProtocolGuard(transport, HANDSHAKE_PROTOCOL_VERSIONS))
        return transport.router.lifespan_context(transport)
