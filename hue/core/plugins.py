"""Load, discover and detect declarative application plugins."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

from hue.core import paths


class PluginError(Exception):
    """A plugin manifest or its resources are invalid."""


@dataclass
class Detect:
    binaries: list[str] = field(default_factory=list)
    configs: list[str] = field(default_factory=list)


@dataclass
class HookPlace:
    after: str
    line: str


@dataclass
class HookWarning:
    pattern: str
    message: str


@dataclass
class HookRequirement:
    command: str
    min_version: str
    message: str



@dataclass
class Hook:
    target: str
    line: str
    position: str = "end"
    create_if_missing: bool = True
    mode: str = "include"
    comment: str = "#"
    comment_end: str = ""
    place: list[HookPlace] = field(default_factory=list)
    refuse_if: list[str] = field(default_factory=list)
    warn_if: list[HookWarning] = field(default_factory=list)
    requires: HookRequirement | None = None


@dataclass
class Reload:
    strategy: str = "none"
    command: str | None = None
    fallback: str | None = None
    process: str | None = None
    note: str = ""
    timeout: float = 5.0


@dataclass
class Plugin:
    id: str
    name: str
    tier: int
    root: Path
    detect: Detect
    output: str
    hooks: list[Hook]
    reload: Reload
    warning: str | None = None

    @property
    def output_path(self) -> Path:
        return paths.expand(self.output)

    @property
    def template_path(self) -> Path:
        return self.root / "template.j2"

    @property
    def preview_path(self) -> Path | None:
        path = self.root / "preview.svg"
        return path if path.is_file() else None

    def hook_target(self, hook: Hook) -> Path:
        return paths.expand(hook.target)

    def hook_line(self, hook: Hook) -> str:
        output = self.output_path
        return hook.line.format(output=paths.contract(output), output_abs=str(output))

    def begin_marker(self, hook: Hook) -> str:
        return f"{hook.comment} >>> hue >>>" + (f" {hook.comment_end}" if hook.comment_end else "")

    def end_marker(self, hook: Hook) -> str:
        return f"{hook.comment} <<< hue <<<" + (f" {hook.comment_end}" if hook.comment_end else "")


def _string(value, name: str, *, optional: bool = False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or (not optional and not value):
        raise ValueError(f"{name} must be a nonempty string")
    return value


def _strings(value, name: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(v, str) or not v for v in value):
        raise ValueError(f"{name} must be an array of nonempty strings")
    return value


def _regex(value, name: str) -> str:
    pattern = _string(value, name)
    re.compile(pattern, re.MULTILINE)
    return pattern


def _rules(value, cls, name: str) -> list:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"{name} must be an array of tables")
    return [cls(**item) for item in value]


def load_plugin(directory) -> Plugin:
    root = Path(directory)
    try:
        with (root / "manifest.toml").open("rb") as file:
            data = tomllib.load(file)
        if not (root / "template.j2").is_file():
            raise ValueError("missing template.j2")
        ident = _string(data["id"], "id")
        # IDs become backup directory names, so they must be single path components.
        if ident in (".", "..") or "/" in ident or "\\" in ident:
            raise ValueError("id must be a single path component")
        name = _string(data["name"], "name")
        tier = data["tier"]
        if type(tier) is not int or tier not in (1, 2, 3):
            raise ValueError("tier must be 1, 2 or 3")
        detect_data = data.get("detect", {})
        detect = Detect(_strings(detect_data.get("binaries", []), "detect.binaries"),
                        _strings(detect_data.get("configs", []), "detect.configs"))
        output = _string(data["output"]["path"], "output.path")
        hook_data = data.get("hook", [])
        if isinstance(hook_data, dict):
            hook_data = [hook_data]
        if not isinstance(hook_data, list):
            raise ValueError("hook must be a table or array of tables")
        hooks = []
        for item in hook_data:
            if not isinstance(item, dict):
                raise ValueError("hook must contain tables")
            hook = Hook(**item)
            hook.place = _rules(hook.place, HookPlace, "hook.place")
            hook.warn_if = _rules(hook.warn_if, HookWarning, "hook.warn_if")
            if hook.requires is not None:
                if not isinstance(hook.requires, dict):
                    raise ValueError("hook.requires must be a table")
                hook.requires = HookRequirement(**hook.requires)
                _string(hook.requires.command, "hook.requires.command")
                _string(hook.requires.message, "hook.requires.message")
                version = _string(hook.requires.min_version, "hook.requires.min_version")
                if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", version):
                    raise ValueError("hook.requires.min_version must be a dotted numeric version")
            _string(hook.target, "hook.target")
            _string(hook.line, "hook.line")
            if hook.position not in ("start", "end", "before_section"):
                raise ValueError("invalid hook.position")
            if hook.mode not in ("include", "replace"):
                raise ValueError("invalid hook.mode")
            if type(hook.create_if_missing) is not bool:
                raise ValueError("hook.create_if_missing must be a boolean")
            if not isinstance(hook.comment, str) or not isinstance(hook.comment_end, str):
                raise ValueError("hook comments must be strings")
            # Fail malformed placeholders at load time rather than during an apply.
            hook.line.format(output="output", output_abs="output_abs")
            for rule in hook.place:
                _regex(rule.after, "hook.place.after")
                _string(rule.line, "hook.place.line")
                rule.line.format(output="output", output_abs="output_abs")
            for pattern in _strings(hook.refuse_if, "hook.refuse_if"):
                _regex(pattern, "hook.refuse_if")
            for rule in hook.warn_if:
                _regex(rule.pattern, "hook.warn_if.pattern")
                _string(rule.message, "hook.warn_if.message")
            hooks.append(hook)
        reload = Reload(**data.get("reload", {}))
        if reload.strategy not in ("signal", "command", "restart", "none"):
            raise ValueError("invalid reload.strategy")
        for key in ("command", "fallback", "process"):
            _string(getattr(reload, key), f"reload.{key}", optional=True)
        if not isinstance(reload.note, str):
            raise ValueError("reload.note must be a string")
        if isinstance(reload.timeout, bool) or not isinstance(reload.timeout, (int, float)) or reload.timeout <= 0:
            raise ValueError("reload.timeout must be a positive number")
        warning = _string(data.get("warning"), "warning", optional=True)
        return Plugin(ident, name, tier, root, detect, output, hooks, reload, warning)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, re.error) as exc:
        raise PluginError(f"{root}: {exc}") from exc


def discover(dirs=None, errors: list | None = None) -> dict[str, Plugin]:
    if dirs is None:
        dirs = [paths.bundled_plugins_dir(), paths.user_plugins_dir()]
    found = {}
    for directory in dirs:
        root = Path(directory)
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            try:
                plugin = load_plugin(child)
            except PluginError as exc:
                if errors is not None:
                    errors.append((child, str(exc)))
                continue
            found[plugin.id] = plugin
    return {p.id: p for p in sorted(found.values(), key=lambda p: (p.tier, p.id))}


def is_detected(plugin: Plugin) -> bool:
    return any(shutil.which(binary) for binary in plugin.detect.binaries) or any(
        paths.expand(config).is_file() for config in plugin.detect.configs
    )


def detected(plugins: dict[str, Plugin]) -> dict[str, Plugin]:
    return {ident: plugin for ident, plugin in plugins.items() if is_detected(plugin)}
