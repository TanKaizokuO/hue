"""XDG path resolution. Every function reads the environment at call time so tests can
point $HOME / $XDG_* at a fixture directory."""

from __future__ import annotations

import os
import re
from pathlib import Path

_VAR = re.compile(r"\$(\w+)|\$\{(\w+)\}")


class UnsafePathError(ValueError):
    """A write destination resolves outside the user's home directory."""


def home() -> Path:
    return Path(os.environ.get("HOME") or os.path.expanduser("~"))


def _xdg(var: str, default: str) -> Path:
    value = os.environ.get(var)
    if value and os.path.isabs(value):
        return Path(value)
    return home() / default


def config_home() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def data_home() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share")


def state_home() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state")


def hue_config_dir() -> Path:
    return config_home() / "hue"


def config_file() -> Path:
    return hue_config_dir() / "config.toml"


def out_dir() -> Path:
    return hue_config_dir() / "out"


def hue_data_dir() -> Path:
    return data_home() / "hue"


def themes_dir() -> Path:
    return hue_data_dir() / "themes"


def user_plugins_dir() -> Path:
    return hue_data_dir() / "plugins"


def bundled_plugins_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "plugins"


def hue_state_dir() -> Path:
    return state_home() / "hue"


def backups_dir() -> Path:
    return hue_state_dir() / "backups"


def journal_path() -> Path:
    return hue_state_dir() / "journal.jsonl"


def hooks_state_path() -> Path:
    return hue_state_dir() / "hooks.json"


def expand(raw: str) -> Path:
    """Expand `~`, `$HOME`, `$XDG_CONFIG_HOME`, `$XDG_DATA_HOME`, `$XDG_STATE_HOME`
    (with XDG defaults when unset) and any other env var in a manifest path."""
    special = {
        "HOME": str(home()),
        "XDG_CONFIG_HOME": str(config_home()),
        "XDG_DATA_HOME": str(data_home()),
        "XDG_STATE_HOME": str(state_home()),
    }

    def sub(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(2)
        if name in special:
            return special[name]
        return os.environ.get(name, m.group(0))

    text = _VAR.sub(sub, raw)
    if text == "~" or text.startswith("~/"):
        text = str(home()) + text[1:]
    return Path(text)


def contract(path: Path) -> str:
    """Render a path with `~` for the home prefix (used in hook lines shown to users)."""
    h = str(home())
    s = str(path)
    if s == h:
        return "~"
    if s.startswith(h + "/"):
        return "~" + s[len(h):]
    return s


def is_under_home(path: Path) -> bool:
    try:
        Path(os.path.abspath(path)).relative_to(os.path.abspath(home()))
        return True
    except ValueError:
        return False


def ensure_writable_under_home(path: Path) -> Path:
    """Resolve a write destination and reject paths outside the resolved home."""
    resolved = Path(path).resolve(strict=False)
    ancestor = resolved
    while True:
        try:
            existing = ancestor.resolve(strict=True)
            break
        except FileNotFoundError:
            ancestor = ancestor.parent
    resolved = existing / resolved.relative_to(ancestor)
    try:
        resolved.relative_to(home().resolve(strict=True))
    except ValueError:
        raise UnsafePathError(f"Write destination is outside $HOME: {path}") from None
    return resolved


def is_hue_owned(path: Path) -> bool:
    p = Path(os.path.abspath(path))
    for root in (hue_config_dir(), hue_data_dir(), hue_state_dir()):
        try:
            p.relative_to(os.path.abspath(root))
            return True
        except ValueError:
            continue
    return False
