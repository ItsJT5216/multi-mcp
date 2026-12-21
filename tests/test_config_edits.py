"""servers.yaml is edited in place: only the text of the changed value moves."""
import asyncio
import stat
import time
from unittest.mock import AsyncMock, patch

from mcp import types
import pytest

from src.multimcp import multi_mcp, yaml_config
from src.multimcp.cli import cmd_refresh
from src.multimcp.multi_mcp import MultiMCP
from src.multimcp.yaml_config import ConfigError, ServerConfig, ToolEntry, load_config, update_config
from src.multimcp.yaml_edit import Replace, edit_yaml

HAND_WRITTEN = """\
# my servers
retrieval: {enabled: true, top_k: 7}   # tuned by hand
servers:
  github:   # work account
    command: "/opt/run github.sh"
    my_note: 'multi-mcp has no such key'
    tools:
      search: {enabled: yes, description: "Find: things"}
      delete_repo:
        enabled: true    # dangerous
      # end of github tools

  exa:
    url: https://mcp.exa.ai/mcp
    tools: {}                 # auto-populated

exclude_servers: [noisy]
"""


def tool(name, description="", schema=None):
    return types.Tool(name=name, description=description, inputSchema=schema or {"type": "object"})


def toggle(server, name, enabled):
    def change(config):
        config.servers[server].tools[name].enabled = enabled
    return change


@pytest.mark.parametrize("before, changes, after", [
    pytest.param("a: 1 # one\nb: 2\n", {"a": Replace(3)}, "a: 3 # one\nb: 2\n", id="value"),
    pytest.param("a: 1", {"a": Replace(3)}, "a: 3", id="no final newline"),
    pytest.param("a: 1", {"b": Replace(2)}, "a: 1\nb: 2", id="add without final newline"),
    pytest.param("a: 1\r\nb: 2\r\n", {"b": Replace(3), "c": {"d": 4}},
                 "a: 1\r\nb: 3\r\nc:\r\n  d: 4\r\n", id="crlf"),
    pytest.param("m: {a: 1, b: 2}  # m\n", {"m": {"a": Replace(3), "c": Replace("x, y")}},
                 "m: {a: 3, b: 2, c: 'x, y'}  # m\n", id="flow mapping"),
    pytest.param("m: {\n  a: 1,  # one\n}\n", {"m": {"b": Replace(2)}},
                 "m: {\n  a: 1, b: 2,  # one\n}\n", id="multi-line flow, trailing comma"),
    pytest.param("m: {}   # empty\nn: 1\n", {"m": {"a": {"b": 1}}},
                 "m:   # empty\n  a:\n    b: 1\nn: 1\n", id="empty braces"),
    pytest.param("m:\n  # none yet\nn: 1\n", {"m": {"a": 1}},
                 "m:\n  a: 1\n  # none yet\nn: 1\n", id="blank value"),
    pytest.param("m: {x: {}, y: ~, z: }\n", {"m": {"x": {"a": 1}, "y": {"a": 1}, "z": {"a": 1}}},
                 "m: {x: {a: 1}, y: {a: 1}, z: {a: 1} }\n", id="empty inside flow"),
    pytest.param("m:\n    a: 1\n# after\n\nn: 2\n", {"m": {"b": Replace(2)}},
                 "m:\n    a: 1\n    b: 2\n# after\n\nn: 2\n", id="keeps indentation width"),
    pytest.param("m:\n  t: |\n    x\n    y\nn: 1\n", {"m": {"t": Replace("z"), "u": Replace(1)}},
                 "m:\n  t: z\n  u: 1\nn: 1\n", id="block scalar"),
    pytest.param("m:\n  s:\n    old: 1\n  k: 1\n", {"m": {"s": Replace({"new": [1]})}},
                 "m:\n  s:\n    new:\n    - 1\n  k: 1\n", id="nested value replaced"),
    pytest.param("s:\n  a:\n    t:\n      x: 1", {"s": {"a": {"t": {"y": 1}, "u": 1}, "b": 1}, "z": 1},
                 "s:\n  a:\n    t:\n      x: 1\n      y: 1\n    u: 1\n  b: 1\nz: 1",
                 id="several levels end on the same line"),
    pytest.param("a: &x on\nb: *x\n", {"b": Replace(False)},
                 "a: &x on\nb: false\n", id="alias replaced by its own value"),
    pytest.param("", {"a": {"b": 1}}, "a:\n  b: 1\n", id="empty file"),
    pytest.param("---\n", {"a": {"b": 1}}, "---\na:\n  b: 1\n", id="empty document"),
    pytest.param("--- {}\n", {"a": 1}, "---\na: 1\n", id="empty braces document"),
    pytest.param("--- # c\n...\n", {"a": 1}, "--- # c\na: 1\n...\n", id="empty document with an end marker"),
    pytest.param("? a\n: 1\n", {"b": Replace(2)}, "? a\n: 1\nb: 2\n", id="explicit key"),
    pytest.param("m: &x\n  a: 1\n", {"m": {"b": Replace(2)}}, "m: &x\n  a: 1\n  b: 2\n", id="anchored mapping"),
    pytest.param("# only a comment", {"a": 1}, "# only a comment\na: 1", id="comments only"),
])
def test_edit_changes_only_the_target(before, changes, after):
    assert edit_yaml(before, changes) == after


@pytest.mark.parametrize("text, changes", [
    ("a: &t {x: 1}\nb: *t\n", {"b": {"x": Replace(2)}}),
    ("a: &t {x: 1}\nb: *t\n", {"a": {"x": Replace(2)}}),
    ("a: &t 1\nb: *t\n", {"a": Replace(2)}),
    ("d: &d {t: {x: 1}}\na:\n  <<: *d\n", {"a": {"t": {"y": 1}}}),
])
def test_edit_refuses_to_change_values_shared_by_an_anchor(text, changes):
    with pytest.raises(ValueError):
        edit_yaml(text, changes)


@pytest.mark.parametrize("name, enabled, old, new", [
    ("search", False, "{enabled: yes,", "{enabled: false,"),
    ("delete_repo", False, "enabled: true    # dangerous", "enabled: false    # dangerous"),
])
def test_toggle_changes_only_that_value(tmp_path, name, enabled, old, new):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)

    update_config(path, toggle("github", name, enabled))

    assert path.read_text() == HAND_WRITTEN.replace(old, new)
    assert load_config(path).servers["github"].tools[name].enabled is enabled


def test_toggle_adds_enabled_when_the_tool_does_not_have_it(tmp_path):
    path = tmp_path / "servers.yaml"
    path.write_text("servers:\n  a:\n    tools:\n      t:\n        description: x  # note\n")
    update_config(path, toggle("a", "t", False))
    assert path.read_text() == (
        "servers:\n  a:\n    tools:\n      t:\n        description: x  # note\n        enabled: false\n"
    )


def test_unchanged_config_is_not_written(tmp_path):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)
    before = path.stat()
    update_config(path, toggle("github", "search", True))
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


async def refresh(path, discovered):
    with patch("src.multimcp.mcp_client.MCPClientManager") as manager:
        manager.return_value.discover_all = AsyncMock(return_value=discovered)
        return await cmd_refresh(yaml_path=path)


@pytest.mark.asyncio
async def test_refresh_adds_new_tools_and_keeps_every_existing_line(tmp_path):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN.replace("enabled: true    # dangerous", "enabled: false    # dangerous"))
    old_lines = path.read_text().splitlines()

    await refresh(path, {
        "github": [tool("search", "Find: things"), tool("delete_repo"), tool("new_tool", "New: caf\u00e9 \U0001f600")],
        "exa": [tool("web_search", "line one\nline two")],
    })

    config = load_config(path)
    assert config.servers["github"].tools["delete_repo"].enabled is False
    assert config.servers["github"].tools["new_tool"] == ToolEntry(
        description="New: caf\u00e9 \U0001f600", input_schema={"type": "object"})
    assert config.servers["exa"].tools["web_search"].description == "line one\nline two"
    kept = path.read_text().splitlines()
    changed = [line for line in old_lines if line not in kept]
    # The one-line entry gains its schema; `tools: {}` loses its braces.
    assert changed == [old_lines[7], old_lines[14]]


@pytest.mark.asyncio
async def test_refresh_leaves_an_unreachable_servers_tools_alone(tmp_path):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)
    update_config(path, toggle("github", "delete_repo", False))
    before = path.read_bytes()

    result = await refresh(path, {"github": None, "exa": None})

    assert path.read_bytes() == before
    assert "Could not reach: github, exa" in result


@pytest.mark.asyncio
async def test_refresh_never_forgets_a_disabled_tool(tmp_path):
    """A disabled tool the server stops listing must still be disabled when it returns."""
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)
    update_config(path, toggle("github", "delete_repo", False))

    await refresh(path, {"github": [tool("search")]})
    gone = load_config(path).servers["github"].tools["delete_repo"]
    assert (gone.enabled, gone.stale) == (False, True)

    await refresh(path, {"github": [tool("search"), tool("delete_repo")]})
    back = load_config(path).servers["github"].tools["delete_repo"]
    assert (back.enabled, back.stale) == (False, False)


@pytest.mark.parametrize("content", [
    pytest.param(b"servers:\n  - ][", id="invalid YAML"),
    pytest.param(b"servers: {a: {idle_timeout_minutes: 5m}}\n", id="invalid value"),
    pytest.param(b"servers: {a: {tools: {t: {enabled: }}}}\n", id="blank enabled"),
    pytest.param("servers: {}\n".encode("utf-16"), id="undecodable"),
])
@pytest.mark.asyncio
async def test_startup_stops_on_a_config_it_cannot_load(tmp_path, monkeypatch, content):
    monkeypatch.setattr("locale.getpreferredencoding", lambda do_setlocale=True: "utf-8")
    path = tmp_path / "servers.yaml"
    path.write_bytes(content)
    server = MultiMCP(transport="stdio")
    server.client_manager.discover_all = AsyncMock()

    with pytest.raises(ConfigError, match="servers.yaml"):
        await server._bootstrap_from_yaml(path)

    server.client_manager.discover_all.assert_not_called()
    with pytest.raises(ConfigError):
        update_config(path, lambda config: config.servers.clear())
    assert path.read_bytes() == content


@pytest.mark.parametrize("content", ["", "servers:\n", "exclude_servers: [noisy]  # loud\nretrieval: {top_k: 7}\n"])
@pytest.mark.asyncio
async def test_config_without_servers_is_kept_and_added_to(tmp_path, content):
    path = tmp_path / "servers.yaml"
    path.write_text(content)
    server = MultiMCP(transport="stdio")
    server.client_manager.discover_all = AsyncMock(return_value={"quiet": [tool("t")]})
    found = {name: {"command": "x"} for name in ("quiet", "noisy")}

    with patch.object(server, "_scan_claude_plugins", return_value={}), \
         patch.object(server, "_scan_claude_desktop_configs", return_value=found):
        config = await server._bootstrap_from_yaml(path)

    assert path.read_text().startswith(content)
    assert load_config(path) == config
    assert config.servers["quiet"].tools["t"].enabled is True
    assert ("noisy" in config.servers) is ("noisy" not in content)


@pytest.mark.asyncio
async def test_toggle_made_during_discovery_survives(tmp_path):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)
    server = MultiMCP(transport="stdio")

    async def discover(_):
        update_config(path, toggle("github", "delete_repo", False))
        return {"new": [tool("t")]}

    server.client_manager.discover_all = discover
    await server._discover_new_servers(load_config(path), {"new": ServerConfig(command="x")}, path)

    config = load_config(path)
    assert config.servers["github"].tools["delete_repo"].enabled is False
    assert "t" in config.servers["new"].tools


@pytest.mark.asyncio
async def test_toggles_are_saved_in_the_order_they_took_effect(tmp_path, monkeypatch):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)
    monkeypatch.setattr(multi_mcp, "YAML_CONFIG_PATH", path)
    server = MultiMCP(transport="stdio")
    delays = iter([0.2, 0])  # the first save is the slow one

    def slow_first(*args):
        time.sleep(next(delays))
        return update_config(*args)

    monkeypatch.setattr(multi_mcp, "update_config", slow_first)
    await asyncio.gather(
        server._toggle_tool(AsyncMock(), "github", "search", False),
        server._toggle_tool(AsyncMock(), "github", "search", True),
    )

    assert load_config(path).servers["github"].tools["search"].enabled is True


def test_edit_is_redone_when_the_file_changes_underneath(tmp_path):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)
    calls = []

    def change(config):
        if not calls:  # another process saves while this edit is being prepared
            path.write_text(HAND_WRITTEN + "sources: [/theirs]\n")
        calls.append(1)
        config.servers["github"].tools["search"].enabled = False

    config = update_config(path, change)

    assert len(calls) == 2
    assert config.sources == ["/theirs"]
    assert path.read_text() == HAND_WRITTEN.replace("{enabled: yes", "{enabled: false") + "sources: [/theirs]\n"


def test_edit_is_redone_when_the_file_is_deleted_underneath(tmp_path):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)

    def change(config):
        path.unlink(missing_ok=True)
        config.servers["new"] = ServerConfig(command="x")

    update_config(path, change)

    assert list(load_config(path).servers) == ["new"]


def test_failed_write_leaves_the_file_whole(tmp_path):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)
    with patch.object(yaml_config.os, "replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            update_config(path, toggle("github", "search", False))
    assert path.read_text() == HAND_WRITTEN
    assert [p.name for p in tmp_path.iterdir()] == ["servers.yaml"]


def test_symlink_and_permissions_are_kept(tmp_path):
    real = tmp_path / "dotfiles.yaml"
    real.write_text(HAND_WRITTEN)
    real.chmod(0o640)
    link = tmp_path / "servers.yaml"
    link.symlink_to(real)

    update_config(link, toggle("github", "search", False))

    assert link.is_symlink()
    assert stat.S_IMODE(real.stat().st_mode) == 0o640
    assert load_config(real).servers["github"].tools["search"].enabled is False


def test_private_config_is_never_readable_by_others(tmp_path, monkeypatch):
    path = tmp_path / "servers.yaml"
    path.write_text(HAND_WRITTEN)
    path.chmod(0o600)
    modes = []

    def fsync(fd):  # the new contents are on disk but not yet swapped in
        modes.append(stat.S_IMODE(yaml_config.os.fstat(fd).st_mode))

    monkeypatch.setattr(yaml_config.os, "fsync", fsync)
    update_config(path, toggle("github", "search", False))

    assert modes == [0o600]


def test_edit_keeps_a_legacy_encoding(tmp_path, monkeypatch):
    monkeypatch.setattr("locale.getpreferredencoding", lambda do_setlocale=True: "cp1252")
    path = tmp_path / "servers.yaml"
    original = "servers:  # caf\u00e9\n  a:\n    command: x\n".encode("cp1252")
    path.write_bytes(original)

    update_config(path, lambda c: c.servers["a"].tools.update(t=ToolEntry(description="\U0001f600 \u00e9")))

    assert path.read_bytes().startswith(original)
    assert load_config(path).servers["a"].tools["t"].description == "\U0001f600 \u00e9"
