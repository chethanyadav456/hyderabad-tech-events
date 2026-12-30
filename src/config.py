"""Configuration loading with environment overrides."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml


class ConfigError(RuntimeError):
    pass


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def validate_config(data: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ConfigError("configuration root must be an object")
    for section in ("location", "filtering", "categories", "sources", "notifications", "http", "pipeline"):
        if section in data and not isinstance(data[section], dict):
            raise ConfigError(f"configuration section {section} must be an object")
    location = data.get("location") or {}
    for key in ("latitude", "longitude", "radius_km"):
        if key in location and not isinstance(location[key], (int, float)):
            raise ConfigError(f"location.{key} must be numeric")
    if "names" in location and not isinstance(location["names"], list):
        raise ConfigError("location.names must be a list")
    sources = data.get("sources") or {}
    for name, section in sources.items():
        if not isinstance(section, dict):
            raise ConfigError(f"sources.{name} must be an object")
        if "enabled" in section and not isinstance(section["enabled"], bool):
            raise ConfigError(f"sources.{name}.enabled must be boolean")
    for section_name in ("categories",):
        values = data.get(section_name) or {}
        for key, keywords in values.items():
            if not isinstance(keywords, list) or any(not isinstance(item, str) for item in keywords):
                raise ConfigError(f"{section_name}.{key} must be a list of strings")


def load_config(path: str | Path = "config/sources.yml", overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    config_path = Path(path)
    if not config_path.exists():
        raise ConfigError(f"configuration file not found: {config_path}")
    with config_path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if overrides:
        data = deep_merge(data, overrides)
    env_overrides: dict[str, Any] = {"notifications": {}}
    if os.getenv("TELEGRAM_DRY_RUN") is not None:
        env_overrides["notifications"]["dry_run"] = os.getenv("TELEGRAM_DRY_RUN", "").lower() not in {"0", "false", "no"}
    if os.getenv("TELEGRAM_MAX_NEW_EVENTS"):
        try:
            env_overrides["notifications"]["max_new_event_notifications"] = int(os.environ["TELEGRAM_MAX_NEW_EVENTS"])
        except ValueError:
            pass
    if env_overrides["notifications"]:
        data = deep_merge(data, env_overrides)
    validate_config(data)
    return data


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent
