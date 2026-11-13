"""Theme schema, contrast checks, and persistent storage."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import tempfile

from . import paths
from .color import contrast_ratio, from_hsl, normalize_hex, to_hsl

COLOR_KEYS = ("background", "surface", "surface_alt", "foreground", "muted", "accent", "accent_fg", "border", "error", "warning", "success")
SCHEMA_VERSION = 1


class ThemeError(ValueError):
    """Invalid, missing, or unusable theme."""


def slugify(name: str) -> str:
    if not isinstance(name, str):
        raise ThemeError("Theme name must be a string")
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise ThemeError("Theme name must contain a letter or digit")
    return slug


@dataclass
class Theme:
    name: str
    mode: str
    colors: dict[str, str]
    ansi: list[str]
    wallpaper: str | None = None
    schema: int = SCHEMA_VERSION

    @property
    def slug(self) -> str:
        return slugify(self.name)

    def to_dict(self) -> dict:
        return {"schema": self.schema, "name": self.name, "mode": self.mode,
                "wallpaper": self.wallpaper, "colors": {**self.colors, "ansi": list(self.ansi)}}

    @classmethod
    def from_dict(cls, d: dict) -> Theme:
        try:
            if not isinstance(d, dict) or not isinstance(d["colors"], dict):
                raise ThemeError("Theme and colors must be objects")
            raw = d["colors"]
            if set(raw) != set(COLOR_KEYS) | {"ansi"}:
                raise ThemeError("Theme colors must contain exactly the required keys and ansi")
            if not isinstance(raw["ansi"], list):
                raise ThemeError("ANSI colors must be a list")
            theme = cls(name=d["name"], mode=d["mode"],
                        colors={key: normalize_hex(raw[key]) for key in COLOR_KEYS},
                        ansi=[normalize_hex(c) for c in raw["ansi"]],
                        wallpaper=d.get("wallpaper"), schema=d["schema"])
            validate(theme)
            return theme
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ThemeError):
                raise
            raise ThemeError(f"Invalid theme: {exc}") from exc


def validate(theme: Theme) -> None:
    try:
        slugify(theme.name)
        if theme.mode not in ("dark", "light"):
            raise ThemeError("Mode must be dark or light")
        if type(theme.schema) is not int or theme.schema != SCHEMA_VERSION:
            raise ThemeError("Unsupported theme schema")
        if theme.wallpaper is not None and not isinstance(theme.wallpaper, str):
            raise ThemeError("Wallpaper must be a string or null")
        if not isinstance(theme.colors, dict) or set(theme.colors) != set(COLOR_KEYS):
            raise ThemeError("Theme colors must contain exactly the required keys")
        if not isinstance(theme.ansi, list) or len(theme.ansi) != 16:
            raise ThemeError("ANSI palette must contain 16 colors")
        for color in (*theme.colors.values(), *theme.ansi):
            normalize_hex(color)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, ThemeError):
            raise
        raise ThemeError(f"Invalid theme: {exc}") from exc


@dataclass
class ContrastCheck:
    fg: str
    bg: str
    ratio: float
    required: float
    ok: bool


def contrast_report(theme: Theme) -> list[ContrastCheck]:
    checks = []
    for fg, required in (("foreground", 4.5), ("muted", 3.0)):
        for bg in ("background", "surface", "surface_alt"):
            ratio = contrast_ratio(theme.colors[fg], theme.colors[bg])
            checks.append(ContrastCheck(fg, bg, ratio, required, ratio >= required))
    for i in range(1, 7):
        ratio = contrast_ratio(theme.ansi[i], theme.colors["background"])
        checks.append(ContrastCheck(f"ansi[{i}]", "background", ratio, 3.0, ratio >= 3.0))
    return checks


def enforce_contrast(theme: Theme) -> Theme:
    validate(theme)
    result = Theme(theme.name, theme.mode, dict(theme.colors), list(theme.ansi), theme.wallpaper, theme.schema)
    for fg in ("foreground", "muted", *(f"ansi[{i}]" for i in range(1, 7))):
        checks = [c for c in contrast_report(result) if c.fg == fg]
        if all(c.ok for c in checks):
            continue
        index = int(fg[5:-1]) if fg.startswith("ansi[") else None
        original = result.ansi[index] if index is not None else result.colors[fg]
        hue, saturation, lightness = to_hsl(original)
        value = None
        for step in range(1, 1025):
            for direction in (-1, 1):
                candidate = from_hsl(hue, saturation, lightness + direction * step / 1024)
                if all(contrast_ratio(candidate, result.colors[c.bg]) >= c.required for c in checks):
                    value = candidate
                    break
            if value is not None:
                break
        if value is None:
            pairs = ", ".join(f"{c.fg} vs {c.bg}" for c in checks if not c.ok)
            raise ThemeError(f"Cannot meet contrast requirements for {pairs}")
        if index is None:
            result.colors[fg] = value
        else:
            result.ansi[index] = value
    return result


def save_theme(theme: Theme) -> str:
    validate(theme)
    directory = paths.themes_dir() / theme.slug
    paths.ensure_writable_under_home(directory / "theme.json")
    directory.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False) as file:
            temp_name = file.name
            json.dump(theme.to_dict(), file, indent=2, ensure_ascii=False)
            file.write("\n")
        os.replace(temp_name, directory / "theme.json")
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)
    return theme.slug


def load_theme(ref: str | Path) -> Theme:
    path = Path(ref).expanduser()
    if not path.exists() and isinstance(ref, str) and "/" not in ref and ref not in (".", ".."):
        path = paths.themes_dir() / ref
    if path.is_dir():
        path = path / "theme.json"
    try:
        with path.open(encoding="utf-8") as file:
            return Theme.from_dict(json.load(file))
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        raise ThemeError(f"Cannot load theme {ref}: {exc}") from exc


def list_themes() -> list[str]:
    root = paths.themes_dir()
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and (p / "theme.json").is_file())
