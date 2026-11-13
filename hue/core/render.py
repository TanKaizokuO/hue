"""Strict Jinja rendering and colour filters for plugin templates."""
from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from hue.core.color import darken, hex_to_rgb, lighten, normalize_hex
from hue.core.palette import COLOR_KEYS, Theme
from hue.core.plugins import Plugin


class RenderError(Exception):
    """A plugin template could not be rendered."""


def _rgb(value: str) -> str:
    r, g, b = hex_to_rgb(value)
    return f"rgb({r}, {g}, {b})"


def _rgba(value: str, alpha) -> str:
    r, g, b = hex_to_rgb(value)
    return f"rgba({r}, {g}, {b}, {alpha})"


def make_env(search_path: Path) -> Environment:
    env = Environment(loader=FileSystemLoader(str(search_path)), undefined=StrictUndefined,
                      keep_trailing_newline=True, autoescape=False)
    env.filters.update(hex=normalize_hex, rgb=_rgb, rgba=_rgba,
                       strip_hash=lambda value: normalize_hex(value)[1:],
                       lighten=lighten, darken=darken)
    return env


def context(theme: Theme) -> dict:
    colors = {key: theme.colors[key] for key in COLOR_KEYS}
    colors["ansi"] = theme.ansi
    result = {"name": theme.name, "mode": theme.mode, "wallpaper": theme.wallpaper,
              "colors": colors, "ansi": theme.ansi}
    result.update({key: theme.colors[key] for key in COLOR_KEYS})
    result.update({f"color{i}": color for i, color in enumerate(theme.ansi)})
    return result


def render(plugin: Plugin, theme: Theme) -> str:
    try:
        return make_env(plugin.root).get_template("template.j2").render(context(theme))
    except Exception as exc:
        raise RenderError(f"{plugin.id}: {exc}") from exc
