"""The comms tools over MCP, inside the service container: Streamable HTTP at `/mcp/http`. The deprecated SSE
transport at `/mcp/sse` was deleted in 0.9.11; the file and `service/sse/` keep their names.

Every tool is declared in a `service/sse/*_tools.py` module and registered here. They live under `service/`
because `mcp/` is not this repo's package: `import mcp` resolves to the PyPI distribution the server comes from,
which is why `service/main.py` loads this file by path (`service/sse/__init__.py`).

The list is the comms tools only. It is what every connected agent reads into its context, so nothing that
is not a comms tool belongs in it.
"""

import logging

from service.config import get_config
from service.sse import (
    agent_tools, channel_tools, compact_tools, console_tools, environment_tools, inbox_tools, lifecycle_tools,
    management_tools, run_tools, self_record_tools, send_tools, shared_file_tools, usage_tools,
)
from service.sse.sdk import ToolServer

logger = logging.getLogger(__name__)

config = get_config()
mcp_server = ToolServer(config.name)

#: In the order the tools are listed to an agent. Each module registers through `registration.register_tools`.
TOOL_MODULES = (
    agent_tools, send_tools, run_tools, console_tools, inbox_tools, channel_tools, shared_file_tools,
    management_tools, usage_tools, self_record_tools, lifecycle_tools, environment_tools, compact_tools,
)
for _module in TOOL_MODULES:
    _module.register(mcp_server)


def setup_mcp_server(app):
    """Mount Streamable HTTP onto the FastAPI app, and return its lifetime.

    The caller enters the returned context for the app's lifetime; Streamable HTTP refuses requests without it.
    """
    cfg = get_config()
    lifetime = mcp_server.mount(app, cfg.mcp_path_prefix)
    logger.info(f"MCP mounted at {cfg.mcp_path_prefix}/http (Streamable HTTP)")
    return lifetime
