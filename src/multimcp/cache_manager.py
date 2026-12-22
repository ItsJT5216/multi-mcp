from __future__ import annotations
from typing import List, Optional, Set
from mcp import types
from src.multimcp.yaml_config import MultiMCPConfig, ToolEntry


def merge_discovered_tools(
    config: MultiMCPConfig,
    server_name: str,
    discovered: Optional[List[types.Tool]],
) -> MultiMCPConfig:
    """Merge newly discovered tools into existing config.

    Rules:
    - New tool: add with enabled=True
    - Existing tool: preserve enabled, update description, clear stale
    - Tool gone from server: mark stale=True, preserve enabled
    - discovered is None (server couldn't be reached): leave its tools alone
    """
    server = config.servers.get(server_name)
    if server is None or discovered is None:
        return config
    discovered_names = {t.name for t in discovered}

    # Mark gone tools as stale
    for tool_name, entry in server.tools.items():
        if tool_name not in discovered_names:
            entry.stale = True

    # Add or update discovered tools
    for tool in discovered:
        # Use getattr: Pydantic v2 doesn't expose model fields in dir(), so
        # spec-based mocks raise AttributeError on direct access.
        schema = getattr(tool, 'inputSchema', None)
        if tool.name in server.tools:
            entry = server.tools[tool.name]
            entry.description = tool.description or ""
            entry.input_schema = schema
            entry.stale = False
        else:
            server.tools[tool.name] = ToolEntry(
                enabled=True,
                stale=False,
                description=tool.description or "",
                input_schema=schema,
            )

    return config


def get_enabled_tools(config: MultiMCPConfig, server_name: str) -> Set[str]:
    """Return set of tool names that should be exposed for a server."""
    server = config.servers.get(server_name)
    if not server:
        return set()
    return {
        name for name, entry in server.tools.items()
        if entry.enabled and not entry.stale
    }
