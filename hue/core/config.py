"""User configuration, stored as TOML under the XDG config directory."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import tempfile

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

from hue.core import paths


@dataclass
class Config:
    disabled: list[str] = field(default_factory=list)
    wallpaper_dirs: list[str] = field(default_factory=lambda: ["~/Pictures"])
    plugin_dirs: list[str] = field(default_factory=list)


def load_config() -> Config:
    try:
        with paths.config_file().open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        return Config()
    defaults = Config()
    values = {}
    for key in ("disabled", "wallpaper_dirs", "plugin_dirs"):
        value = data.get(key, getattr(defaults, key))
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError(f"{key} must be an array of strings")
        values[key] = value
    return Config(**values)


def save_config(cfg: Config) -> None:
    path = paths.config_file()
    paths.ensure_writable_under_home(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for key in ("disabled", "wallpaper_dirs", "plugin_dirs"):
        value = getattr(cfg, key)
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError(f"{key} must be an array of strings")
        lines.append(f"{key} = [" + ", ".join(json.dumps(item, ensure_ascii=False) for item in value) + "]\n")
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            name = file.name
            file.writelines(lines)
        os.replace(name, path)
    finally:
        if name is not None and os.path.exists(name):
            os.unlink(name)


def enabled(plugins, cfg: Config) -> dict:
    disabled = set(cfg.disabled)
    return {key: plugin for key, plugin in plugins.items() if key not in disabled}
