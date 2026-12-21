from __future__ import annotations
from functools import partial
import locale
import os
from pathlib import Path
import stat
from typing import Any, Callable, Literal, Optional
import uuid
import yaml
from pydantic import BaseModel, Field, model_validator
from src.multimcp.yaml_edit import Replace, edit_yaml


class ConfigError(ValueError):
    """servers.yaml exists but can't be loaded or edited. It is left untouched."""


class _ConfigModel(BaseModel):
    @model_validator(mode="before")  # pyre-ignore[56]
    @classmethod
    def _blank_means_default(cls, data: Any) -> Any:
        """Treat a key with nothing after it (``tools:``) as if it were left out."""
        if data is None:
            return {}
        if isinstance(data, dict):
            return {key: value for key, value in data.items() if value is not None}
        return data


class ToolEntry(_ConfigModel):
    enabled: bool = True
    stale: bool = False
    description: str = ""
    input_schema: Optional[dict] = None


class ServerConfig(_ConfigModel):
    command: Optional[str] = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: Optional[str] = None
    type: Literal["stdio", "sse", "http", "streamablehttp"] = "stdio"
    always_on: bool = False
    idle_timeout_minutes: int = 5
    tool_call_timeout_seconds: Optional[float] = Field(default=None, gt=0)  # pyre-ignore[6]
    """Max seconds to wait for a tool call response from this server.

    When *None* (the default) tool calls wait indefinitely (previous behavior).
    When set, a hung backend returns a timeout error to the caller instead of
    stalling the request forever; repeated timeouts trip the proxy's
    circuit breaker and auto-quarantine the tool.
    """
    tools: dict[str, ToolEntry] = Field(default_factory=dict)
    triggers: list[str] = Field(default_factory=list)


class RetrievalSettings(_ConfigModel):
    """Configuration for the intelligent tool retrieval pipeline."""
    enabled: bool = False
    top_k: int = Field(default=15, ge=1)  # pyre-ignore[6]
    full_description_count: int = Field(default=3, ge=0)  # pyre-ignore[6]
    anchor_tools: list[str] = Field(default_factory=list)
    # Phase 2 fields
    shadow_mode: bool = False
    scorer: Literal["bmxf", "keyword"] = "bmxf"
    max_k: int = Field(default=20, ge=1, le=20)  # pyre-ignore[6]
    enable_routing_tool: bool = True
    enable_telemetry: bool = True
    telemetry_poll_interval: int = Field(default=30, ge=5)  # pyre-ignore[6]
    # Phase 4 rollout fields
    canary_percentage: float = Field(default=0.0, ge=0.0, le=100.0)  # pyre-ignore[6]
    rollout_stage: Literal["shadow", "canary", "ga"] = "shadow"
    # Logging
    log_path: str = ""


class ProfileConfig(_ConfigModel):
    """Per-profile tool allow-list. Keys are server names, values are lists of allowed tool names."""
    servers: dict[str, list[str]] = Field(default_factory=dict)


class MultiMCPConfig(_ConfigModel):
    servers: dict[str, ServerConfig] = Field(default_factory=dict)
    profiles: dict[str, ProfileConfig] = Field(default_factory=dict)
    sources: list[str] = Field(default_factory=list)
    """Extra file/directory paths to scan for MCP configs (in addition to auto-detected editors)."""
    exclude_sources: list[str] = Field(default_factory=list)
    """File paths to skip during auto-scan (e.g. to ignore a specific editor's config)."""
    exclude_servers: list[str] = Field(default_factory=list)
    """Server names to never auto-import, even if found in editor configs."""
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    backup_dir: Optional[str] = None
    """Directory in which to store .bak files created before writing any tool config.

    When *None* (the default) each backup is placed in the same directory as the
    config file being modified.  Set this to an absolute path to collect all
    backups in a single location, e.g.::

        backup_dir: /home/alice/.config/multi-mcp/backups
    """


def load_config(path: Path) -> Optional[MultiMCPConfig]:
    """Load the YAML config, or return None when the file does not exist.

    Raises ConfigError for a file that exists but can't be loaded, so it is
    never mistaken for a missing one.
    """
    try:
        text, _ = _decode(path.read_bytes())
        return _parse(text)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, yaml.YAMLError) as e:
        raise ConfigError(f"Could not load {path}: {e}") from e


def update_config(path: Path, change: Callable[[MultiMCPConfig], object]) -> MultiMCPConfig:
    """Apply *change* to the config and write only the values it changed.

    *change* gets the config as the file has it right now and modifies it in
    place. The values that differ afterwards are edited into the file's text;
    everything else in the file stays exactly as it was. A missing file is
    created. *change* can run more than once: if another process writes the file
    in the meantime, it is applied again to the new contents.

    Values can be added or changed but not removed. Raises ConfigError if the
    file can't be loaded or edited, and OSError if it can't be written.
    """
    while True:
        before: Optional[bytes]
        mode: Optional[int]
        try:
            # Opened for writing too, so a read-only config stays read-only
            # even though the swap below would only need the directory.
            with open(path, "r+b") as f:
                before = f.read()
                mode = stat.S_IMODE(os.fstat(f.fileno()).st_mode)
        except FileNotFoundError:
            before, mode = None, None
        try:
            text, encoding = _decode(before or b"")
            config = _parse(text)
            updated = config.model_copy(deep=True)
            change(updated)
            changes = _changes(config, updated)
            if not changes:
                return updated
            edited = edit_yaml(text, changes, ascii_only=encoding != "utf-8")
        except (ValueError, yaml.YAMLError) as e:
            raise ConfigError(f"Could not update {path}: {e}") from e
        if _swap(path, before, edited.encode(encoding), mode):
            return updated


def _decode(data: bytes) -> tuple[str, str]:
    """Return the text and the encoding it was in."""
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        # Configs saved before UTF-8 was enforced used the locale encoding
        # (e.g. cp1252 on Windows); read them the way they were written.
        encoding = locale.getpreferredencoding(False)
        return data.decode(encoding), encoding


def _parse(text: str) -> MultiMCPConfig:
    return MultiMCPConfig.model_validate(yaml.safe_load(text))


def _changes(before: BaseModel, after: BaseModel) -> dict[str, Any]:
    """Return what differs between two configs, as a changes tree for edit_yaml."""
    changes: dict[str, Any] = {}
    for name in type(after).model_fields:
        old, new = getattr(before, name), getattr(after, name)
        if old == new:
            continue
        if isinstance(new, BaseModel):
            changes[name] = _changes(old, new)
        elif isinstance(new, dict) and any(isinstance(v, BaseModel) for v in new.values()):
            changes[name] = {
                key: _changes(old[key], value) if key in old else value.model_dump()
                for key, value in new.items()
                if old.get(key) != value
            }
        else:
            changes[name] = Replace(new)
    return changes


def _swap(path: Path, before: Optional[bytes], after: bytes, mode: Optional[int]) -> bool:
    """Atomically replace the file, unless it no longer holds *before*.

    The new contents are written beside the file and renamed over it, so a
    crash or a concurrent reader never sees a half-written config. *mode* is the
    file's permissions, or None for a new file, which gets the default ones.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    target = path.resolve()  # a symlinked config stays a symlink
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")

    opener = None
    if mode is not None:
        # Never readable by more people than the config itself, which can hold secrets.
        opener = partial(os.open, mode=mode)
    try:
        with open(temp, "wb", opener=opener) as f:
            f.write(after)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(temp, mode)  # the umask may have taken bits away
        current: Optional[bytes]
        try:
            current = target.read_bytes()
        except FileNotFoundError:
            current = None
        if current != before:
            return False
        os.replace(temp, target)
        return True
    finally:
        temp.unlink(missing_ok=True)
