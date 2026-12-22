"""Tests for yaml_config fixes."""

import pytest
from pathlib import Path
from src.multimcp.yaml_config import ConfigError, load_config


def test_load_config_file_not_found_returns_none(tmp_path):
    """Missing file should return None without error."""
    assert load_config(tmp_path / "nonexistent.yaml") is None


def test_load_config_invalid_yaml_raises(tmp_path):
    """Malformed YAML must not look like an empty config."""
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("servers:\n  - ][invalid yaml")
    with pytest.raises(ConfigError, match="bad.yaml"):
        load_config(bad_yaml)


def test_load_config_invalid_schema_raises(tmp_path):
    """Valid YAML but invalid schema must not look like an empty config."""
    bad_schema = tmp_path / "bad_schema.yaml"
    bad_schema.write_text("servers:\n  test:\n    command: 123\n    type: invalid_type")
    with pytest.raises(ConfigError, match="bad_schema.yaml"):
        load_config(bad_schema)


def test_load_config_valid_yaml_works(tmp_path):
    """Valid YAML should load correctly."""
    good_yaml = tmp_path / "good.yaml"
    good_yaml.write_text("servers:\n  test:\n    command: echo\n    type: stdio\n")
    config = load_config(good_yaml)
    assert "test" in config.servers
    assert config.servers["test"].command == "echo"


def test_load_config_empty_file_returns_empty(tmp_path):
    """Empty YAML file should return empty config."""
    empty = tmp_path / "empty.yaml"
    empty.write_text("")
    config = load_config(empty)
    assert config.servers == {}
