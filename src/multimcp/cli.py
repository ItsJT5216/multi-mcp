from __future__ import annotations
from pathlib import Path
from typing import Any, Dict, List, Optional
from src.multimcp.yaml_config import MultiMCPConfig, load_config, update_config
from src.multimcp.cache_manager import merge_discovered_tools
from src.utils.logger import get_logger

logger = get_logger("multi_mcp.cli")
DEFAULT_YAML = Path.home() / ".config" / "multi-mcp" / "servers.yaml"

# ---------------------------------------------------------------------------
# Adapter install / scan defaults
# ---------------------------------------------------------------------------

_DEFAULT_SERVER_NAME: str = "multi-mcp"
_DEFAULT_SERVER_CONFIG: Dict[str, Any] = {
    "command": "uvx",
    "args": ["--from", "multi-mcp", "multi-mcp", "--transport", "sse"],
}


def cmd_list(
    yaml_path: Path = DEFAULT_YAML,
    server_filter: Optional[str] = None,
    disabled_only: bool = False,
) -> str:
    config = load_config(yaml_path)
    if config is None or not config.servers:
        return "No servers configured. Run: multi-mcp start (first run will discover servers)"

    lines = []
    for server_name, server_config in config.servers.items():
        if server_filter and server_name != server_filter:
            continue
        enabled_count = sum(1 for t in server_config.tools.values() if t.enabled and not t.stale)
        total = len(server_config.tools)
        if lines:
            lines.append("")
        lines.append(f"[{server_name}] ({enabled_count}/{total} tools enabled)")
        for tool_name, entry in sorted(server_config.tools.items()):
            if disabled_only and entry.enabled and not entry.stale:
                continue
            if entry.stale:
                status = "⚠"
                label = f" [stale]"
            elif entry.enabled:
                status = "✓"
                label = ""
            else:
                status = "✗"
                label = ""
            lines.append(f"  {status} {tool_name}{label}")

    return "\n".join(lines)


def cmd_status(yaml_path: Path = DEFAULT_YAML) -> str:
    config = load_config(yaml_path)
    if config is None or not config.servers:
        return "No servers configured."

    lines = ["Multi-MCP Status", "=" * 40]
    for server_name, server_config in config.servers.items():
        stale = sum(1 for t in server_config.tools.values() if t.stale)
        enabled = sum(1 for t in server_config.tools.values() if t.enabled and not t.stale)
        disabled = sum(1 for t in server_config.tools.values() if not t.enabled and not t.stale)
        mode = "always_on" if server_config.always_on else f"lazy ({server_config.idle_timeout_minutes}m timeout)"
        lines.append(f"\n{server_name}")
        lines.append(f"  Mode:     {mode}")
        lines.append(f"  Tools:    {enabled} enabled, {disabled} disabled, {stale} stale")
        if server_config.command:
            lines.append(f"  Command:  {server_config.command}")
        elif server_config.url:
            lines.append(f"  URL:      {server_config.url}")

    return "\n".join(lines)


async def cmd_refresh(
    server_filter: Optional[str] = None,
    yaml_path: Path = DEFAULT_YAML,
) -> str:
    from src.multimcp.mcp_client import MCPClientManager

    config = load_config(yaml_path)
    if config is None or not config.servers:
        return "No servers configured."

    manager = MCPClientManager()
    if server_filter:
        if server_filter not in config.servers:
            return f"Unknown server: {server_filter}"
        partial = MultiMCPConfig(servers={server_filter: config.servers[server_filter]})
    else:
        partial = config

    discovered = await manager.discover_all(partial)

    def merge(current: MultiMCPConfig) -> None:
        for name, tools in discovered.items():
            merge_discovered_tools(current, name, tools)

    update_config(yaml_path, merge)

    reached = {name: tools for name, tools in discovered.items() if tools is not None}
    unreachable = [name for name, tools in discovered.items() if tools is None]
    zero_tool_servers = [name for name, tools in reached.items() if not tools]
    total_tools = sum(len(tools) for tools in reached.values())
    warning = ""
    if zero_tool_servers:
        warning += f"\n⚠️  0 tools discovered for: {', '.join(zero_tool_servers)} — check server config"
    if unreachable:
        warning += f"\n⚠️  Could not reach: {', '.join(unreachable)} — their tools were left as they were"
    return f"✅ Refreshed {len(reached)} server(s), {total_tools} tools discovered. Saved to {yaml_path}{warning}"


# ---------------------------------------------------------------------------
# Adapter install / scan commands
# ---------------------------------------------------------------------------


def cmd_install(
    tool: Optional[str] = None,
    server_name: Optional[str] = None,
    server_config: Optional[Dict[str, Any]] = None,
    yaml_path: Path = DEFAULT_YAML,
) -> str:
    """Register *server_name* / *server_config* into one or all AI tool configs.

    When *tool* is None every registered adapter is attempted.  When *tool* is
    a string only the matching adapter is used.

    Returns a human-readable multi-line summary of results.
    """
    from src.multimcp.adapters import configure_registry, get_adapter, list_adapters
    from src.multimcp.adapters.base import MCPConfigAdapter as _MCPAdapter

    # Propagate backup_dir from YAML config into the adapter registry so that
    # every write_config call creates a .bak before overwriting.
    yaml_path = Path(yaml_path).expanduser().resolve()
    yaml_config = load_config(yaml_path)
    _raw_backup_dir = yaml_config.backup_dir if yaml_config else None
    if _raw_backup_dir and _raw_backup_dir.strip():
        candidate = Path(_raw_backup_dir).expanduser()
        if not candidate.is_absolute():
            candidate = yaml_path.parent / candidate
        backup_dir = candidate.resolve()
    else:
        backup_dir = None
    configure_registry(backup_dir=backup_dir)

    effective_name = server_name if server_name is not None else _DEFAULT_SERVER_NAME
    effective_config = server_config if server_config is not None else _DEFAULT_SERVER_CONFIG

    if tool is not None:
        adapter = get_adapter(tool)
        if adapter is None:
            return f"❌ Unknown tool: {tool}"
        adapters: List[_MCPAdapter] = [adapter]
    else:
        adapters = list_adapters()

    lines: List[str] = []
    for adapter in adapters:
        display = adapter.display_name
        if not adapter.is_supported():
            lines.append(f"⏭  {display} — skipped (not supported on this platform)")
            continue
        try:
            adapter.register_server(effective_name, effective_config)
            cfg_path = adapter.config_path()
            lines.append(f"✅ {display} — registered at {cfg_path}")
        except NotImplementedError as exc:
            lines.append(f"⚠️  {display} — {exc}")
        except (OSError, ValueError) as exc:
            lines.append(f"❌ {display} — {exc}")

    return "\n".join(lines)


def cmd_scan(tool: Optional[str] = None) -> str:
    """Scan one or all AI tool configs and report registered MCP servers.

    When *tool* is None every registered adapter is scanned.  When *tool* is a
    string only the matching adapter is scanned.

    Returns a human-readable multi-line summary.
    """
    from src.multimcp.adapters import get_adapter, list_adapters
    from src.multimcp.adapters.base import MCPConfigAdapter as _MCPAdapter

    if tool is not None:
        adapter = get_adapter(tool)
        if adapter is None:
            return f"❌ Unknown tool: {tool}"
        adapters: List[_MCPAdapter] = [adapter]
    else:
        adapters = list_adapters()

    lines: List[str] = []
    for adapter in adapters:
        display = adapter.display_name
        if not adapter.is_supported():
            lines.append(f"⏭  {display} — not supported on this platform")
            continue
        try:
            servers = adapter.discover_servers()
        except NotImplementedError as exc:
            lines.append(f"ℹ️  {display} — {exc}")
            continue
        except (OSError, ValueError) as exc:
            lines.append(f"❌ {display} — {exc}")
            continue

        count = len(servers)
        if count == 0:
            lines.append(f"{display} — no servers configured")
        else:
            lines.append(f"{display} — {count} server(s):")
            for srv_name, srv_cfg in servers.items():
                if "command" in srv_cfg:
                    detail = srv_cfg["command"]
                elif "url" in srv_cfg:
                    detail = srv_cfg["url"]
                elif "config_file" in srv_cfg:
                    detail = srv_cfg["config_file"]
                else:
                    detail = "(no details)"
                lines.append(f"  • {srv_name}: {detail}")

    return "\n".join(lines)
