import pytest
import yaml
from pathlib import Path
from src.multimcp.yaml_config import ToolEntry, ServerConfig, MultiMCPConfig, load_config, update_config

def test_tool_entry_defaults():
    t = ToolEntry()
    assert t.enabled is True
    assert t.stale is False
    assert t.description == ""

def test_server_config_defaults():
    s = ServerConfig()
    assert s.always_on is False
    assert s.idle_timeout_minutes == 5
    assert s.tools == {}

def test_load_config_from_yaml(tmp_path):
    content = """
servers:
  github:
    command: /usr/bin/run-github.sh
    always_on: true
    tools:
      search_repositories:
        enabled: true
      create_gist:
        enabled: false
"""
    path = tmp_path / "config.yaml"
    path.write_text(content)
    config = load_config(path)
    assert "github" in config.servers
    assert config.servers["github"].always_on is True
    assert config.servers["github"].tools["search_repositories"].enabled is True
    assert config.servers["github"].tools["create_gist"].enabled is False

def test_save_and_reload_config(tmp_path):
    config = MultiMCPConfig(servers={
        "exa": ServerConfig(
            url="https://mcp.exa.ai/mcp",
            always_on=False,
            tools={"web_search_exa": ToolEntry(enabled=True, description="Search the web")}
        )
    })
    path = tmp_path / "config.yaml"
    update_config(path, lambda c: c.servers.update(config.servers))
    reloaded = load_config(path)
    assert reloaded.servers["exa"].tools["web_search_exa"].enabled is True
    assert reloaded.servers["exa"].tools["web_search_exa"].description == "Search the web"

def test_load_missing_file_returns_none(tmp_path):
    assert load_config(tmp_path / "missing.yaml") is None


def test_load_config_reads_legacy_locale_encoded_file(tmp_path, monkeypatch):
    """A config written in the locale encoding before UTF-8 was enforced still loads."""
    monkeypatch.setattr("locale.getpreferredencoding", lambda do_setlocale=True: "cp1252")
    yaml_text = (
        "servers:\n"
        "  cafe:\n"
        "    command: cafe-server\n"
        "    tools:\n"
        "      order:\n"
        "        enabled: false\n"
        "        description: Order a café au lait\n"
    )
    cfg_path = tmp_path / "servers.yaml"
    cfg_path.write_bytes(yaml_text.encode("cp1252"))

    cfg = load_config(cfg_path)

    tool = cfg.servers["cafe"].tools["order"]
    assert tool.enabled is False
    assert tool.description == "Order a café au lait"
