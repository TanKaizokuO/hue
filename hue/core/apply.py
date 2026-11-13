"""Render before touching configs; keep first-touch metadata for exact restoration.

Only generated files are replaced wholesale. Include targets are edited as bytes,
so their encoding, line endings, and user changes outside hue's block survive.

A durable write-ahead snapshot rolls interrupted applies back before apply,
restore, or undo. Journal snapshots retain each applied plugin's own theme.
Include placement, conflicts and installed-version requirements are preflighted
before first-touch backups or application writes, including in dry-run mode.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import difflib
import json
import os
from pathlib import Path
import shlex
import signal
import stat
import subprocess
import tempfile
from types import SimpleNamespace
from typing import Callable

from hue.core import paths
from hue.core.config import Config, enabled, load_config
from hue.core.hooks import HookConflict, check_requirement, plan_insertion
from hue.core.palette import Theme, save_theme
from hue.core.plugins import Plugin, Reload, discover, is_detected
from hue.core.render import RenderError, render

Runner = Callable[[str, float], tuple[int, str]]


@dataclass
class PluginResult:
    id: str
    status: str
    message: str = ""
    output: Path | None = None
    hooks_added: int = 0


@dataclass
class ApplyResult:
    theme: str
    results: list[PluginResult]
    diff: str = ""
    dry_run: bool = False

    @property
    def exit_code(self) -> int:
        return 2 if any(r.status == "reload_failed" for r in self.results) else 0


class ApplyAborted(Exception):
    """Preflight failed; no application files have been changed."""


class NothingToUndo(Exception):
    """There is no earlier theme in the current apply history."""


def ensure_safe() -> None:
    if os.geteuid() == 0:
        raise PermissionError("hue must not run as root")


def _safe(path: Path, *, follow: bool = True) -> Path:
    path = Path(os.path.abspath(path))
    resolved = path.resolve() if follow else path.parent.resolve() / path.name
    if not paths.is_under_home(path) or not resolved.is_relative_to(paths.home().resolve()):
        raise PermissionError(f"refusing to write outside HOME: {path}")
    return path


def _managed(path: Path) -> Path:
    path = _safe(path)
    if not paths.is_hue_owned(path) or not paths.is_hue_owned(path.resolve()):
        raise PermissionError(f"not a hue-owned path: {path}")
    return path


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _missing_dirs(parent: Path) -> list[str]:
    _safe(parent)
    missing = []
    current = parent
    while not current.exists():
        missing.append(str(current))
        current = current.parent
    return missing


def _mkdir(parent: Path) -> list[str]:
    missing = _missing_dirs(parent)
    parent.mkdir(parents=True, exist_ok=True)
    return missing


def _write(path: Path, content: bytes, mode: int | None = None) -> bool:
    _safe(path)
    if path.exists() and not path.is_symlink() and path.read_bytes() == content:
        return False
    _mkdir(path.parent)
    if mode is None and path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
    fd, raw = tempfile.mkstemp(prefix=".hue-", dir=path.parent)
    temporary = Path(raw)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def _json_write(path: Path, value: dict) -> None:
    _write(_managed(path), (json.dumps(value, indent=2) + "\n").encode())


def _state() -> dict:
    path = _managed(paths.hooks_state_path())
    if not path.exists():
        return {"plugins": {}, "created_dirs": []}
    return json.loads(path.read_text())


def _pending_path() -> Path:
    return _managed(paths.hooks_state_path().with_name("hooks.pending.json"))


def _snapshot(path: Path, *, managed: bool = False, follow: bool = True) -> dict:
    """Keep transaction backups inline, independently of first-touch backups."""
    path = _managed(path) if managed else _safe(path, follow=follow)
    return {
        "target": str(path), "managed": managed, "follow": follow,
        "created": not _exists(path),
        "original_link": os.readlink(path) if path.is_symlink() else None,
        "content": _encode(path.read_bytes()) if path.exists() and not path.is_symlink() else None,
        "permissions": stat.S_IMODE(path.stat().st_mode) if path.exists() else None,
    }


def _recover_pending(*, dry_run: bool = False) -> set[str]:
    """Roll an interrupted apply back before using its hooks or journal."""
    pending_path = _pending_path()
    if not pending_path.exists():
        return set()
    if dry_run:
        raise ApplyAborted("incomplete apply transaction; run apply or restore to recover it")
    pending = json.loads(pending_path.read_text())
    for record in pending["files"]:
        target = Path(record["target"])
        if record["managed"]:
            _managed(target)
        else:
            _safe(target, follow=record["follow"])
    for record in reversed(pending["files"]):
        target = Path(record["target"])
        if record["follow"] and not record["managed"]:
            target = _safe(target.resolve())
        if record["created"]:
            target.unlink(missing_ok=True)
        elif record["original_link"] is not None:
            target.unlink(missing_ok=True)
            _mkdir(target.parent)
            target.symlink_to(record["original_link"])
        else:
            _write(target, _decode(record["content"]), record["permissions"])
    for raw in sorted(set(pending["created_dirs"]), key=lambda p: len(Path(p).parts), reverse=True):
        directory = _safe(Path(raw))
        try:
            directory.rmdir()
        except OSError:
            pass
    _json_write(paths.hooks_state_path(), pending["previous_state"])
    pending_path.unlink()
    return set(pending["state"]["plugins"]) - pending["previous_state"]["plugins"].keys()


def _encode(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _decode(value: str) -> bytes:
    return base64.b64decode(value)


def _block_span(data: bytes, begin: bytes, end: bytes) -> tuple[int, int] | None:
    starts, ends = [], []
    offset = 0
    for line in data.splitlines(keepends=True):
        text = line.rstrip(b"\r\n")
        if text == begin:
            starts.append(offset)
        if text == end:
            ends.append(offset + len(line))
        offset += len(line)
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ApplyAborted("ambiguous or incomplete hue markers; repair the target before proceeding")
    return starts[0], ends[0]


def _remove_hook_block(data: bytes, span: tuple[int, int], record: dict) -> bytes:
    """Remove a tracked block, retaining any ambiguously owned separator."""
    start, finish = span
    if record.get("separator"):
        anchor = record.get("separator_anchor")
        if anchor is None and record.get("backup"):
            anchor = _encode(_managed(Path(record["backup"])).read_bytes())
        # Only remove our newline when its original prefix is still
        # immediately adjacent. A user's new line must remain intact.
        if anchor and data[:start].endswith(_decode(anchor) + b"\n"):
            start -= 1
    return data[:start] + data[finish:]


def _diff(path: Path, before: bytes, after: bytes) -> str:
    if before == after:
        return ""
    # surrogateescape round-trips non-UTF-8 user configuration unchanged.
    old = before.decode("utf-8", "surrogateescape").splitlines(keepends=True)
    new = after.decode("utf-8", "surrogateescape").splitlines(keepends=True)
    return "".join(difflib.unified_diff(old, new, fromfile=str(path), tofile=str(path)))


def _default_runner(cmd: str, timeout: float) -> tuple[int, str]:
    with subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, start_new_session=True) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
            return process.returncode, output
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            return 124, "timeout"


def reload_plugin(plugin: Plugin, runner: Runner | None = None) -> tuple[bool, str]:
    if os.environ.get("HUE_NO_RELOAD") == "1":
        return True, "reload skipped (HUE_NO_RELOAD)"
    reload = plugin.reload
    if reload.strategy == "none":
        return True, reload.note or "no reload required"
    run = runner or _default_runner

    def execute(command: str) -> tuple[int, str]:
        try:
            return run(command, reload.timeout)
        except subprocess.TimeoutExpired:
            return 124, "timeout"
        except OSError as exc:
            return 1, str(exc)

    if reload.process:
        code, message = execute(f"pgrep -x {shlex.quote(reload.process)}")
        if code == 1:
            return True, "not running"
        if code != 0:
            return False, message or f"process check failed ({code})"
    if not reload.command:
        return False, "reload command is missing"
    code, message = execute(reload.command)
    if code and reload.fallback:
        code, message = execute(reload.fallback)
    return code == 0, message.strip() or ("reloaded" if code == 0 else f"reload failed ({code})")


def _reload_all(plugins: list[Plugin], results: list[PluginResult], runner: Runner | None) -> None:
    if not plugins:
        return
    with ThreadPoolExecutor(max_workers=min(32, len(plugins))) as pool:
        futures = [pool.submit(reload_plugin, plugin, runner) for plugin in plugins]
        for result, future in zip(results, futures):
            ok, message = future.result()
            result.status = "ok" if ok else "reload_failed"
            result.message = "; ".join(part for part in (result.message, message) if part)


def journal_entries() -> list[dict]:
    path = _managed(paths.journal_path())
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _journal(theme: Theme, plugins: list[Plugin], files: list[str], hooks: list[str],
             undo_target: int | None, plugin_themes: dict[str, dict]) -> None:
    entries = journal_entries()
    index = len(entries)
    previous = entries[-1].get("cursor", index - 1) if entries else None
    entry = {
        "time": datetime.now(timezone.utc).isoformat(),
        "theme": theme.slug, "theme_dict": theme.to_dict(),
        "plugins": [plugin.id for plugin in plugins],
        "files": files, "hooks_added": hooks,
        "plugin_themes": plugin_themes,
        "action": "undo" if undo_target is not None else "apply",
        "previous": previous,
        "cursor": undo_target if undo_target is not None else index,
    }
    path = _managed(paths.journal_path())
    _mkdir(path.parent)
    with path.open("ab") as stream:
        stream.write((json.dumps(entry) + "\n").encode())
        stream.flush()
        os.fsync(stream.fileno())


@dataclass
class _HookPlan:
    target: Path
    before: bytes
    after: bytes
    record: dict
    first_touch: bool
    link: bool = False
    changed: bool = False
    warnings: tuple[str, ...] = ()


def _plan_hook(plugin: Plugin, hook, records: dict, timestamp: str) -> _HookPlan | None:
    raw = _safe(plugin.hook_target(hook), follow=hook.mode != "replace")
    # Include symlinks are edited at their referent, retaining the user's link.
    target = _safe(raw.resolve()) if hook.mode == "include" else raw
    key = str(target)
    exists = _exists(target)
    if not exists and not hook.create_if_missing:
        return None
    before = target.read_bytes() if target.exists() else b""
    record = records.get(key)
    first_touch = record is None
    if first_touch:
        backup = _managed(paths.backups_dir() / plugin.id / timestamp / f"{len(records)}.bak")
        record = {
            "target": key, "mode": hook.mode, "created": not exists,
            "created_dirs": [], "backup": str(backup) if exists else None,
            "permissions": stat.S_IMODE(target.stat().st_mode) if target.exists() else None,
            "original_link": os.readlink(target) if target.is_symlink() else None,
        }
        records[key] = record
    elif record["mode"] != hook.mode:
        raise ApplyAborted(f"hook mode changed for {target}; restore the plugin first")
    if hook.mode == "replace":
        desired = plugin.output_path.absolute()
        changed = not target.is_symlink() or target.readlink() != desired
        return _HookPlan(target, before, b"", record, first_touch, link=True, changed=changed)
    begin, end = plugin.begin_marker(hook).encode(), plugin.end_marker(hook).encode()
    span = _block_span(
        before, record.get("begin", begin.decode()).encode(),
        record.get("end", end.decode()).encode(),
    )
    if first_touch and span:
        raise ApplyAborted(f"untracked hue markers in {target}; refusing to adopt user content")
    cleaned = _remove_hook_block(before, span, record) if span else before
    output = plugin.output_path
    insertion = plan_insertion(
        cleaned, hook,
        lambda line: line.format(output=paths.contract(output), output_abs=str(output)),
    )
    block = begin + b"\n" + insertion.line.encode() + b"\n" + end + b"\n"
    prefix = cleaned[:insertion.offset]
    separator = bool(prefix and not prefix.endswith(b"\n"))
    after = prefix + (b"\n" if separator else b"") + block + cleaned[insertion.offset:]
    if separator:
        record["separator_anchor"] = _encode(prefix)
    else:
        record.pop("separator_anchor", None)
    record.update(begin=begin.decode(), end=end.decode(), block=_encode(block),
                  inserted=_encode((b"\n" if separator else b"") + block), separator=separator)
    return _HookPlan(target, before, after, record, first_touch, changed=before != after,
                     warnings=tuple(insertion.warnings))


def configured_plugins(cfg: Config) -> dict[str, Plugin]:
    """Bundled, user and config.toml ``plugin_dirs`` plugins (later dirs win)."""
    return discover([paths.bundled_plugins_dir(), paths.user_plugins_dir(),
                     *(paths.expand(raw) for raw in cfg.plugin_dirs)])


def apply(theme: Theme, only: list[str] | None = None, dry_run: bool = False,
          plugins: dict | None = None, config: Config | None = None,
          runner: Runner | None = None) -> ApplyResult:
    return _apply(theme, only, dry_run, plugins, config, runner)


def _apply(theme: Theme, only=None, dry_run=False, plugins=None, config=None,
           runner=None, undo_target=None, theme_overrides=None) -> ApplyResult:
    ensure_safe()
    _recover_pending(dry_run=dry_run)
    cfg = load_config() if config is None else config
    if plugins is None:
        available = configured_plugins(cfg)
    else:
        available = plugins
    if only is not None:
        unknown = set(only) - available.keys()
        if unknown:
            raise ValueError(f"unknown plugin ids: {', '.join(sorted(unknown))}")
    selected = [p for id, p in enabled(available, cfg).items()
                if (only is None or id in only) and is_detected(p)]
    previous_state = _state()
    state = deepcopy(previous_state)
    for path in (paths.out_dir(), paths.themes_dir() / theme.slug / "theme.json",
                 paths.hooks_state_path(), paths.journal_path(), paths.backups_dir()):
        _managed(path)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    plans: dict[str, list[_HookPlan]] = {}
    outputs: dict[str, bytes] = {}
    warnings: dict[str, list[str]] = {}
    differences = []
    owners = {target: id for id, record in state["plugins"].items() for target in record["targets"]}
    output_owners = {}
    for id, stored in state["plugins"].items():
        output_owners.setdefault(Path(stored["output"]).resolve(), set()).add(id)
    # Every render and every path/marker check completes before any persistent write.
    with tempfile.TemporaryDirectory(prefix="hue-render-") as temporary:
        for index, plugin in enumerate(selected):
            if not plugin.id or Path(plugin.id).name != plugin.id or plugin.id in (".", ".."):
                raise ValueError(f"invalid plugin id: {plugin.id}")
            output = _managed(plugin.output_path)
            if output == paths.out_dir().absolute() or not output.resolve().is_relative_to(paths.out_dir().resolve()):
                raise PermissionError(f"output must be inside hue out directory: {output}")
            canonical = output.resolve()
            if output_owners.get(canonical, set()) - {plugin.id}:
                raise ApplyAborted(f"plugins share output: {output}")
            output_owners.setdefault(canonical, set()).add(plugin.id)
            plugin_theme = Theme.from_dict(theme_overrides[plugin.id]) if theme_overrides else theme
            try:
                rendered = render(plugin, plugin_theme).encode()
            except RenderError as exc:
                raise ApplyAborted(f"{plugin.id}: {exc}") from exc
            stage = Path(temporary) / str(index)
            stage.write_bytes(rendered)
            outputs[plugin.id] = stage.read_bytes()
            old = output.read_bytes() if output.exists() else b""
            differences.append(_diff(output, old, rendered))
            stored = state["plugins"].setdefault(plugin.id, {"targets": {}, "output": str(output)})
            if stored["output"] != str(output):
                raise ApplyAborted(f"output changed for {plugin.id}; restore the plugin first")
            stored["reload"] = asdict(plugin.reload)
            stored["theme_dict"] = plugin_theme.to_dict()
            plans[plugin.id] = []
            warnings[plugin.id] = []
            for hook in plugin.hooks:
                try:
                    if hook.mode == "include":
                        warning = check_requirement(hook, runner or _default_runner)
                        if warning:
                            warnings[plugin.id].append(warning)
                    plan = _plan_hook(plugin, hook, stored["targets"], timestamp)
                except HookConflict as exc:
                    raise ApplyAborted(f"{plugin.id}: {plugin.hook_target(hook)}: {exc}") from exc
                if plan is None:
                    continue
                warnings[plugin.id].extend(plan.warnings)
                key = str(plan.target)
                if key in owners and owners[key] != plugin.id:
                    raise ApplyAborted(f"plugins share hook target: {plan.target}")
                if any(existing.target == plan.target for existing in plans[plugin.id]):
                    raise ApplyAborted(f"duplicate hook target: {plan.target}")
                owners[key] = plugin.id
                if plan.target == output or paths.is_hue_owned(plan.target):
                    raise ApplyAborted(f"hook target must be separate from hue-managed files: {plan.target}")
                plans[plugin.id].append(plan)
                if plan.link:
                    if plan.changed:
                        differences.append(_diff(plan.target, plan.before,
                                                 f"symlink -> {output}\n".encode()))
                else:
                    differences.append(_diff(plan.target, plan.before, plan.after))
    results = [PluginResult(
        p.id, "ok", output=p.output_path,
        message="; ".join(
            ([p.warning or "replace mode: original target backed up and replaced by a symlink"]
             if any(plan.link for plan in plans[p.id]) else []) + warnings[p.id]
        ),
        hooks_added=sum(plan.changed for plan in plans[p.id]),
    ) for p in selected]
    result = ApplyResult(theme.slug, results, "".join(differences), dry_run)
    if dry_run:
        return result
    # Preserve originals before replacing any output or target.
    for plugin in selected:
        for plan in plans[plugin.id]:
            if plan.first_touch and plan.record["backup"]:
                _write(_managed(Path(plan.record["backup"])), plan.before, plan.record["permissions"])
    theme_file = paths.themes_dir() / theme.slug / "theme.json"
    if not theme_file.exists():
        save_theme(theme)
    # The write-ahead record includes every output/target's pre-transaction bytes
    # and all first-touch restoration metadata, before any app file is changed.
    snapshots, created_dirs = [], []
    for plugin in selected:
        snapshots.append(_snapshot(plugin.output_path, managed=True))
        for plan in plans[plugin.id]:
            if not plan.changed:
                continue
            snapshots.append(_snapshot(plan.target, follow=not plan.link))
            missing = _missing_dirs(plan.target.parent)
            plan.record["created_dirs"].extend(d for d in missing if d not in plan.record["created_dirs"])
            state["created_dirs"].extend(d for d in missing if d not in state["created_dirs"])
            created_dirs.extend(missing)
    _json_write(_pending_path(), {
        "previous_state": previous_state, "state": state,
        "files": snapshots, "created_dirs": created_dirs,
    })
    written, added = [], []
    for plugin in selected:
        if _write(_managed(plugin.output_path), outputs[plugin.id]):
            written.append(str(plugin.output_path))
        for plan in plans[plugin.id]:
            if not plan.changed:
                continue
            _mkdir(plan.target.parent)
            if plan.link:
                fd, name = tempfile.mkstemp(prefix=".hue-", dir=plan.target.parent)
                os.close(fd)
                temporary_link = Path(name)
                temporary_link.unlink()
                try:
                    temporary_link.symlink_to(plugin.output_path.absolute())
                    os.replace(temporary_link, plan.target)
                finally:
                    temporary_link.unlink(missing_ok=True)
            else:
                _write(plan.target, plan.after, plan.record["permissions"])
            written.append(str(plan.target))
            added.append(str(plan.target))
    _json_write(paths.hooks_state_path(), state)
    _pending_path().unlink()
    _reload_all(selected, results, runner)
    _journal(theme, selected, written, added, undo_target, {
        id: stored["theme_dict"] for id, stored in state["plugins"].items() if "theme_dict" in stored
    })
    return result


def hook_status(plugin: Plugin) -> dict[str, str]:
    statuses = {}
    for hook in plugin.hooks:
        target = plugin.hook_target(hook)
        key = str(target)
        if not _exists(target):
            statuses[key] = "no-target"
        elif hook.mode == "replace":
            statuses[key] = "replaced" if target.is_symlink() and target.resolve() == plugin.output_path.resolve() else "missing"
        else:
            try:
                span = _block_span(target.read_bytes(), plugin.begin_marker(hook).encode(), plugin.end_marker(hook).encode())
                statuses[key] = "present" if span else "missing"
            except (OSError, ApplyAborted):
                statuses[key] = "missing"
    return statuses


def _restore_include(target: Path, record: dict) -> None:
    _safe(target)
    linked = target.resolve() != target
    target = _safe(target.resolve())
    if not target.exists():
        if not record["created"]:
            backup = _managed(Path(record["backup"]))
            _write(target, backup.read_bytes(), record["permissions"])
        return
    data = target.read_bytes()
    span = _block_span(data, record["begin"].encode(), record["end"].encode())
    if span:
        remaining = _remove_hook_block(data, span, record)
        if record["created"] and not remaining and not linked:
            target.unlink()
        else:
            _write(target, remaining, record["permissions"])
    elif record["created"] and not data and not linked:
        target.unlink()


def restore(plugin_ids: list[str] | None = None, runner: Runner | None = None) -> list[PluginResult]:
    ensure_safe()
    recovered = _recover_pending()
    state = _state()
    ids = list(state["plugins"]) if plugin_ids is None else list(dict.fromkeys(plugin_ids))
    unknown = set(ids) - state["plugins"].keys() - recovered
    if unknown:
        raise ValueError(f"unknown applied plugin ids: {', '.join(sorted(unknown))}")
    ids = [id for id in ids if id in state["plugins"]]
    # Validate all paths and include markers before making changes.
    for id in ids:
        stored = state["plugins"][id]
        _managed(Path(stored["output"]))
        for key, record in stored["targets"].items():
            target = _safe(Path(key), follow=record["mode"] != "replace")
            if record["backup"]:
                _managed(Path(record["backup"]))
            if record["mode"] == "include" and target.exists():
                _block_span(target.read_bytes(), record["begin"].encode(), record["end"].encode())
    results, reloads = [], []
    for id in ids:
        stored = state["plugins"][id]
        for key, record in stored["targets"].items():
            target = Path(key)
            if record["mode"] == "include":
                _restore_include(target, record)
            elif record["created"]:
                target.unlink(missing_ok=True)
            elif record.get("original_link") is not None:
                target.unlink(missing_ok=True)
                _mkdir(target.parent)
                target.symlink_to(record["original_link"])
            else:
                _write(target, Path(record["backup"]).read_bytes(), record["permissions"])
        output = _managed(Path(stored["output"]))
        if not any(other_id != id and Path(other["output"]).resolve() == output.resolve()
                   for other_id, other in state["plugins"].items()):
            output.unlink(missing_ok=True)
        reloads.append(SimpleNamespace(reload=Reload(**stored.get("reload", {}))))
        results.append(PluginResult(id, "ok", output=output))
        del state["plugins"][id]
    remaining_dirs = []
    for raw in sorted(set(state["created_dirs"]), key=lambda p: len(Path(p).parts), reverse=True):
        directory = _safe(Path(raw))
        if directory == paths.home().absolute():
            raise PermissionError("refusing to remove HOME")
        try:
            directory.rmdir()
        except FileNotFoundError:
            pass
        except OSError:
            remaining_dirs.append(raw)
    state["created_dirs"] = remaining_dirs
    if ids or paths.hooks_state_path().exists():
        _json_write(paths.hooks_state_path(), state)
    _reload_all(reloads, results, runner)
    return results


def undo(runner: Runner | None = None) -> ApplyResult:
    ensure_safe()
    _recover_pending()
    entries = journal_entries()
    if len(entries) < 2:
        raise NothingToUndo("no previous theme to apply")
    cursor = entries[-1].get("cursor", len(entries) - 1)
    previous = entries[cursor].get("previous", cursor - 1 if cursor > 0 else None)
    if previous is None:
        raise NothingToUndo("no previous theme to apply")
    entry = entries[previous]
    desired = entry.get("plugin_themes")
    if desired is None:
        # Older journals recorded only each apply's selected plugins.
        desired = {}
        history = previous
        while history is not None:
            old = entries[history]
            for id in old["plugins"]:
                desired.setdefault(id, old["theme_dict"])
            history = old.get("previous", history - 1 if history > 0 else None)
    introduced = set(_state()["plugins"]) - desired.keys()
    restored = restore(sorted(introduced), runner=runner) if introduced else []
    result = _apply(Theme.from_dict(entry["theme_dict"]), only=list(desired),
                    runner=runner, undo_target=previous, theme_overrides=desired)
    result.results.extend(restored)
    return result
