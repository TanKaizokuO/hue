"""Apply/restore tests use only fixture HOME and injected reload runners."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import shlex
import sys
import time
import tomllib

import pytest

from hue.core import apply as engine, paths
from hue.core.config import Config
from hue.core.plugins import Detect, Hook, HookRequirement, HookWarning, Plugin, Reload, load_plugin


@pytest.fixture(autouse=True)
def non_root(monkeypatch):
    monkeypatch.setattr(engine.os, "geteuid", lambda: 1000)


@pytest.fixture
def plugin_factory(tmp_path, fake_home):
    def make(id="test", hooks=None, template="{{ background }}\n", reload=None):
        root = tmp_path / "plugins" / id
        root.mkdir(parents=True)
        (root / "template.j2").write_text(template)
        detected = fake_home / f"{id}.installed"
        detected.touch()
        return Plugin(
            id=id, name=id, tier=1, root=root,
            detect=Detect(binaries=[], configs=[str(detected)]),
            output=f"$XDG_CONFIG_HOME/hue/out/{id}.conf",
            hooks=hooks if hooks is not None else [Hook(target=f"~/.config/{id}/config", line="include {output}")],
            reload=reload or Reload(),
        )
    return make


def apply_plugin(theme, plugin, **kwargs):
    return engine.apply(theme, plugins={plugin.id: plugin}, config=Config(), **kwargs)


@pytest.mark.parametrize("position", ["start", "end"])
@pytest.mark.parametrize("original", [b"setting=yes\n", b"setting=yes", b"", b"a\r\nb\r\n", b"raw=\xff"])
def test_repeated_apply_restore_is_byte_exact(theme, plugin_factory, fake_home, original, position):
    target = fake_home / "app" / "config"
    target.parent.mkdir()
    target.write_bytes(original)
    plugin = plugin_factory(hooks=[Hook(str(target), "include {output}", position=position)])
    for color in ("#112233", "#445566", "#778899"):
        changed = replace(theme, colors={**theme.colors, "background": color})
        apply_plugin(changed, plugin)
    engine.restore()
    assert target.read_bytes() == original
    assert not plugin.output_path.exists()


def test_missing_targets_multihook_and_css_cleanup(theme, plugin_factory, fake_home):
    first = fake_home / "new" / "nested" / "config"
    second = fake_home / "css" / "theme.css"
    skipped = fake_home / "untouched" / "config"
    plugin = plugin_factory(hooks=[
        Hook(str(first), "include {output}"),
        Hook(str(second), '@import "{output_abs}";', position="start", comment="/*", comment_end="*/"),
        Hook(str(skipped), "include {output}", create_if_missing=False),
    ])
    for _ in range(3):
        result = apply_plugin(theme, plugin)
    assert result.results[0].hooks_added == 0
    assert b"/* >>> hue >>> */" in second.read_bytes()
    assert not skipped.exists()
    assert engine.hook_status(plugin)[str(skipped)] == "no-target"
    engine.restore()
    assert not (fake_home / "new").exists()
    assert not (fake_home / "css").exists()
    assert not (fake_home / "untouched").exists()


def test_idempotent_apply_and_dry_run(theme, plugin_factory):
    plugin = plugin_factory()
    apply_plugin(theme, plugin)
    target = plugin.hook_target(plugin.hooks[0])
    before = (target.read_bytes(), plugin.output_path.read_bytes())
    assert apply_plugin(theme, plugin, dry_run=True).diff == ""
    apply_plugin(theme, plugin)
    assert (target.read_bytes(), plugin.output_path.read_bytes()) == before
    assert target.read_text().count(">>> hue >>>") == 1


def test_dry_run_writes_nothing(theme, plugin_factory, fake_home):
    plugin = plugin_factory()
    before = sorted(str(p.relative_to(fake_home)) for p in fake_home.rglob("*"))
    result = apply_plugin(theme, plugin, dry_run=True)
    assert result.dry_run and "include" in result.diff and theme.colors["background"] in result.diff
    assert sorted(str(p.relative_to(fake_home)) for p in fake_home.rglob("*")) == before


def test_user_edits_outside_markers_survive(theme, plugin_factory, fake_home):
    target = fake_home / "config"
    target.write_bytes(b"original without newline")
    plugin = plugin_factory(hooks=[Hook(str(target), "include {output}")])
    apply_plugin(theme, plugin)
    target.write_bytes(b"prepended\n" + target.read_bytes() + b"appended\n")
    engine.restore()
    assert target.read_bytes() == b"prepended\noriginal without newlineappended\n"


def test_render_failure_changes_nothing(theme, plugin_factory, fake_home):
    good = plugin_factory("good")
    bad = plugin_factory("bad", template="{{ nonexistent }}")
    before = {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()}
    before_paths = set(fake_home.rglob("*"))
    with pytest.raises(engine.ApplyAborted):
        engine.apply(theme, plugins={p.id: p for p in (good, bad)}, config=Config())
    assert {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()} == before
    assert not paths.hue_state_dir().exists()
    assert set(fake_home.rglob("*")) == before_paths


@pytest.mark.parametrize("code,message", [(1, "failed"), (124, "timeout")])
def test_reload_failure_is_partial_apply(theme, plugin_factory, monkeypatch, code, message):
    monkeypatch.delenv("HUE_NO_RELOAD")
    plugin = plugin_factory(reload=Reload(strategy="command", command="reload", timeout=0.25))
    calls = []
    def runner(cmd, timeout):
        calls.append((cmd, timeout))
        return code, message
    result = apply_plugin(theme, plugin, runner=runner)
    assert result.exit_code == 2
    assert result.results[0].status == "reload_failed"
    assert message in result.results[0].message
    assert calls == [("reload", 0.25)]
    assert plugin.output_path.exists()


def test_reload_process_fallback_and_env(plugin_factory, monkeypatch):
    plugin = plugin_factory(reload=Reload(strategy="signal", command="primary", fallback="fallback", process="app"))
    calls = []
    def runner(cmd, timeout):
        calls.append(cmd)
        return (1, "failed") if cmd == "primary" else (0, "done")
    assert engine.reload_plugin(plugin, runner) == (True, "reload skipped (HUE_NO_RELOAD)")
    assert calls == []
    monkeypatch.delenv("HUE_NO_RELOAD")
    assert engine.reload_plugin(plugin, runner)[0]
    assert calls == ["pgrep -x app", "primary", "fallback"]
    calls.clear()
    def absent(cmd, timeout):
        calls.append(cmd)
        return 1, ""
    assert engine.reload_plugin(plugin, absent) == (True, "not running")
    assert calls == ["pgrep -x app"]


def test_replace_mode_backup_and_restore(theme, plugin_factory, fake_home):
    target = fake_home / "app.conf"
    original = b"original\x00\xff\n"
    target.write_bytes(original)
    plugin = plugin_factory(hooks=[Hook(str(target), "", mode="replace")])
    result = apply_plugin(theme, plugin)
    assert target.is_symlink() and target.resolve() == plugin.output_path
    assert "replace" in result.results[0].message
    assert engine.hook_status(plugin)[str(target)] == "replaced"
    assert any(p.read_bytes() == original for p in paths.backups_dir().rglob("*") if p.is_file())
    engine.restore()
    assert not target.is_symlink() and target.read_bytes() == original


def test_restore_selected_plugin_only(theme, plugin_factory):
    first, second = plugin_factory("first"), plugin_factory("second")
    engine.apply(theme, plugins={p.id: p for p in (first, second)}, config=Config())
    result = engine.restore(["first"])
    assert [r.id for r in result] == ["first"]
    assert not first.output_path.exists()
    assert second.output_path.exists()
    assert "present" in engine.hook_status(second).values()
    engine.restore()
    assert not second.output_path.exists()


def test_undo_walks_back_and_journals(theme, plugin_factory, monkeypatch):
    plugin = plugin_factory()
    monkeypatch.setattr(engine, "configured_plugins", lambda cfg: {plugin.id: plugin})
    with pytest.raises(engine.NothingToUndo):
        engine.undo()
    apply_plugin(theme, plugin)
    with pytest.raises(engine.NothingToUndo):
        engine.undo()
    for name, color in (("Second", "#123456"), ("Third", "#abcdef")):
        apply_plugin(replace(theme, name=name, colors={**theme.colors, "background": color}), plugin)
    assert engine.undo().theme == "second"
    assert plugin.output_path.read_text() == "#123456\n"
    assert engine.undo().theme == theme.slug
    assert plugin.output_path.read_text() == theme.colors["background"] + "\n"
    assert len(engine.journal_entries()) == 5
    assert engine.journal_entries()[-1]["theme_dict"] == theme.to_dict()
    with pytest.raises(engine.NothingToUndo):
        engine.undo()


def test_resolution_filters_and_unknown_ids(theme, plugin_factory):
    first, second = plugin_factory("first"), plugin_factory("second")
    plugins = {p.id: p for p in (first, second)}
    with pytest.raises(ValueError, match="unknown"):
        engine.apply(theme, only=["missing"], plugins=plugins, config=Config())
    result = engine.apply(theme, plugins=plugins, config=Config(disabled=["first"]))
    assert [r.id for r in result.results] == ["second"]
    assert not first.output_path.exists()


def test_ensure_safe_rejects_root(monkeypatch):
    monkeypatch.setattr(engine.os, "geteuid", lambda: 0)
    with pytest.raises(PermissionError):
        engine.ensure_safe()


def test_rejects_outside_home_and_symlink_escape(theme, plugin_factory, tmp_path, fake_home):
    outside = tmp_path / "outside"
    outside.mkdir()
    for target in (outside / "config", fake_home / "escape" / "config"):
        if target.is_relative_to(fake_home):
            (fake_home / "escape").symlink_to(outside, target_is_directory=True)
        plugin = plugin_factory(id="escape" if target.is_relative_to(fake_home) else "outside", hooks=[Hook(str(target), "include {output}")])
        with pytest.raises(PermissionError):
            apply_plugin(theme, plugin)
        assert not target.exists()


def test_output_must_be_in_managed_output_dir(theme, plugin_factory, fake_home):
    plugin = plugin_factory()
    plugin.output = str(fake_home / "not-managed")
    with pytest.raises(PermissionError):
        apply_plugin(theme, plugin)
    assert not (fake_home / "not-managed").exists()


def test_backups_are_first_touch_only(theme, plugin_factory, fake_home):
    target = fake_home / "config"
    target.write_bytes(b"original")
    target.chmod(0o640)
    plugin = plugin_factory(hooks=[Hook(str(target), "include {output}")])
    apply_plugin(theme, plugin)
    backup = next(p for p in paths.backups_dir().rglob("*") if p.is_file())
    for name in ("Second", "Third"):
        apply_plugin(replace(theme, name=name), plugin)
    assert [p for p in paths.backups_dir().rglob("*") if p.is_file()] == [backup]
    assert backup.read_bytes() == b"original"
    engine.restore()
    assert target.read_bytes() == b"original"
    assert target.stat().st_mode & 0o777 == 0o640


def test_created_config_retains_user_content_on_restore(theme, plugin_factory):
    plugin = plugin_factory()
    apply_plugin(theme, plugin)
    target = plugin.hook_target(plugin.hooks[0])
    target.write_bytes(target.read_bytes() + b"user setting\n")
    engine.restore()
    assert target.read_bytes() == b"user setting\n"


def test_reload_timeout_exception(plugin_factory, monkeypatch):
    import subprocess
    monkeypatch.delenv("HUE_NO_RELOAD")
    plugin = plugin_factory(reload=Reload(strategy="command", command="reload", timeout=0.1))
    def runner(cmd, timeout):
        raise subprocess.TimeoutExpired(cmd, timeout)
    assert engine.reload_plugin(plugin, runner) == (False, "timeout")


def test_reloads_run_in_parallel(theme, plugin_factory, monkeypatch):
    from threading import Barrier
    monkeypatch.delenv("HUE_NO_RELOAD")
    plugins = {
        id: plugin_factory(id, reload=Reload(strategy="command", command=id))
        for id in ("first", "second")
    }
    barrier = Barrier(2)
    def runner(cmd, timeout):
        barrier.wait(timeout=2)
        return 0, "reloaded"
    result = engine.apply(theme, plugins=plugins, config=Config(), runner=runner)
    assert [r.status for r in result.results] == ["ok", "ok"]


def test_replace_created_target_and_directories_are_removed(theme, plugin_factory, fake_home):
    target = fake_home / "new" / "nested" / "config"
    plugin = plugin_factory(hooks=[Hook(str(target), "unused", mode="replace")])
    apply_plugin(theme, plugin)
    assert target.is_symlink()
    engine.restore()
    assert not (fake_home / "new").exists()


def test_replace_restores_original_symlink(theme, plugin_factory, fake_home):
    original = fake_home / "original"
    original.write_bytes(b"original bytes")
    target = fake_home / "linked"
    target.symlink_to("original")
    plugin = plugin_factory(hooks=[Hook(str(target), "unused", mode="replace")])
    apply_plugin(theme, plugin)
    engine.restore()
    assert target.is_symlink() and str(target.readlink()) == "original"
    assert original.read_bytes() == b"original bytes"


def test_undetected_and_only_filters(theme, plugin_factory):
    first, second = plugin_factory("first"), plugin_factory("second")
    plugins = {p.id: p for p in (first, second)}
    result = engine.apply(theme, plugins=plugins, config=Config(), only=["second"])
    assert [r.id for r in result.results] == ["second"]
    assert not first.output_path.exists()
    Path(first.detect.configs[0]).unlink()
    result = engine.apply(theme, plugins=plugins, config=Config(), only=["first"])
    assert result.results == []


def test_output_only_plugin_restores(theme, plugin_factory):
    plugin = plugin_factory(hooks=[])
    apply_plugin(theme, plugin)
    assert plugin.output_path.exists()
    assert engine.hook_status(plugin) == {}
    engine.restore()
    assert not plugin.output_path.exists()


def test_selected_restore_cleans_shared_created_parents(theme, plugin_factory, fake_home):
    shared = fake_home / "new" / "shared"
    first = plugin_factory("first", hooks=[Hook(str(shared / "first"), "include {output}")])
    second = plugin_factory("second", hooks=[Hook(str(shared / "second"), "include {output}")])
    engine.apply(theme, plugins={p.id: p for p in (first, second)}, config=Config())
    engine.restore(["first"])
    assert (shared / "second").exists()
    engine.restore(["second"])
    assert not (fake_home / "new").exists()


@pytest.mark.parametrize("operation", ["apply", "restore", "restore_selected", "undo"])
@pytest.mark.parametrize("reapply", [False, True])
def test_failed_state_save_recovers_transaction(theme, plugin_factory, fake_home, monkeypatch,
                                               operation, reapply):
    target = fake_home / "config"
    target.write_bytes(b"original")
    created = fake_home / "new" / "config"
    plugin = plugin_factory(hooks=[
        Hook(str(target), "include {output}"),
        Hook(str(created), "include {output}"),
    ])
    monkeypatch.setattr(engine, "configured_plugins", lambda cfg: {plugin.id: plugin})
    if reapply:
        apply_plugin(theme, plugin)
    else:
        plugin.output_path.parent.mkdir(parents=True)
        plugin.output_path.write_bytes(b"previous output")
    before = (target.read_bytes(), plugin.output_path.read_bytes())
    old_state = engine._state()
    save = engine._json_write

    def fail_state_save(path, value):
        if path == paths.hooks_state_path():
            raise OSError("injected hooks state failure")
        save(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_json_write", fail_state_save)
        changed = replace(theme, name="Interrupted", colors={**theme.colors, "background": "#123456"})
        with pytest.raises(OSError, match="injected"):
            apply_plugin(changed, plugin)
    assert b">>> hue >>>" in target.read_bytes()
    if operation == "apply":
        apply_plugin(theme, plugin)
        engine.restore()
        assert target.read_bytes() == b"original"
        assert not created.exists()
    elif operation.startswith("restore"):
        engine.restore([plugin.id] if operation == "restore_selected" else None)
        assert target.read_bytes() == b"original"
        assert not created.exists()
        if not reapply:
            assert plugin.output_path.read_bytes() == b"previous output"
    else:
        with pytest.raises(engine.NothingToUndo):
            engine.undo()
        assert (target.read_bytes(), plugin.output_path.read_bytes()) == before
        assert engine._state() == old_state
        assert created.exists() == reapply
    assert not paths.hooks_state_path().with_name("hooks.pending.json").exists()


@pytest.mark.parametrize("alias", [False, True])
def test_output_ownership_includes_persisted_plugins(theme, plugin_factory, alias):
    first, second = plugin_factory("first"), plugin_factory("second")
    apply_plugin(theme, first)
    output = first.output_path
    if alias:
        link = output.parent / "alias"
        link.symlink_to(output.parent, target_is_directory=True)
        output = link / output.name
    second.output = str(output)
    original = first.output_path.read_bytes()
    with pytest.raises(engine.ApplyAborted, match="share output"):
        apply_plugin(replace(theme, colors={**theme.colors, "background": "#123456"}), second)
    assert first.output_path.read_bytes() == original
    assert not second.hook_target(second.hooks[0]).exists()
    # Historical state may already contain shared outputs; a selected restore
    # must not break the plugin that remains applied.
    state = engine._state()
    state["plugins"][second.id] = {"targets": {}, "output": str(output)}
    engine._json_write(paths.hooks_state_path(), state)
    engine.restore([first.id])
    assert output.read_bytes() == original
    engine.restore([second.id])
    assert not output.exists()


def test_restore_preserves_user_newline_before_markers(theme, plugin_factory, fake_home):
    target = fake_home / "config"
    target.write_bytes(b"original")
    plugin = plugin_factory(hooks=[Hook(str(target), "include {output}")])
    apply_plugin(theme, plugin)
    target.write_bytes(target.read_bytes().replace(b"# >>> hue >>>", b"user setting\n# >>> hue >>>"))
    apply_plugin(theme, plugin)
    engine.restore()
    assert target.read_bytes() == b"original\nuser setting\n"


@pytest.mark.parametrize("created", [False, True])
def test_restore_follows_new_include_symlink(theme, plugin_factory, fake_home, created):
    target = fake_home / "config"
    if not created:
        target.write_bytes(b"original")
    plugin = plugin_factory(hooks=[Hook(str(target), "include {output}")])
    apply_plugin(theme, plugin)
    referent = fake_home / "referent"
    referent.write_bytes(target.read_bytes())
    target.unlink()
    target.symlink_to("referent")
    engine.restore()
    assert target.is_symlink() and target.readlink() == Path("referent")
    assert referent.read_bytes() == (b"" if created else b"original")


@pytest.mark.parametrize("created", [False, True])
@pytest.mark.parametrize("mode", ["include", "replace"])
def test_restore_recovers_deleted_target(theme, plugin_factory, fake_home, created, mode):
    target = fake_home / "config"
    if not created:
        target.write_bytes(b"original")
        target.chmod(0o640)
    plugin = plugin_factory(hooks=[Hook(str(target), "include {output}", mode=mode)])
    apply_plugin(theme, plugin)
    target.unlink()
    engine.restore()
    if created:
        assert not target.exists()
    else:
        assert target.read_bytes() == b"original"
        assert target.stat().st_mode & 0o777 == 0o640
    assert engine._state()["plugins"] == {}


def test_undo_restores_each_plugins_previous_state(theme, plugin_factory, monkeypatch):
    first, second, third = (plugin_factory(id) for id in ("first", "second", "third"))
    plugins = {p.id: p for p in (first, second, third)}
    monkeypatch.setattr(engine, "configured_plugins", lambda cfg: plugins)
    second_theme = replace(theme, name="Second", colors={**theme.colors, "background": "#123456"})
    third_theme = replace(theme, name="Third", colors={**theme.colors, "background": "#abcdef"})
    engine.apply(theme, plugins=plugins, config=Config(), only=[first.id])
    engine.apply(second_theme, plugins=plugins, config=Config(), only=[second.id])
    engine.apply(third_theme, plugins=plugins, config=Config())
    result = engine.undo()
    assert result.theme == second_theme.slug
    assert first.output_path.read_text() == theme.colors["background"] + "\n"
    assert second.output_path.read_text() == "#123456\n"
    assert not third.output_path.exists()
    assert not third.hook_target(third.hooks[0]).exists()
    engine.undo()
    assert first.output_path.read_text() == theme.colors["background"] + "\n"
    assert not second.output_path.exists()
    assert set(engine._state()["plugins"]) == {first.id}
    assert len(engine.journal_entries()) == 5


def test_reload_timeout_kills_own_descendants(tmp_path, monkeypatch):
    child = tmp_path / "child.py"
    ready, sentinel = tmp_path / "ready", tmp_path / "sentinel"
    child.write_text(
        "from pathlib import Path\nimport time\n"
        f"Path({str(ready)!r}).touch()\ntime.sleep(0.6)\n"
        f"Path({str(sentinel)!r}).touch()\n"
    )
    script = tmp_path / "reload.sh"
    script.write_text(f"#!/bin/sh\n{shlex.quote(sys.executable)} {shlex.quote(str(child))} &\nwait\n")
    script.chmod(0o700)
    popen = engine.subprocess.Popen
    spawned = []

    def spawn(*args, **kwargs):
        process = popen(*args, **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(engine.subprocess, "Popen", spawn)
    assert engine._default_runner(shlex.quote(str(script)), 0.3) == (124, "timeout")
    assert ready.exists()
    assert spawned[0].poll() is not None
    time.sleep(0.7)
    assert not sentinel.exists()


@pytest.mark.parametrize("original", [
    b"[general]",
    b"[general]\nlive_config_reload = true\n",
    b"# caf\xc3\xa9\r\n[general] # settings\r\nlive_config_reload = true\r\n",
    b"[window]\nopacity = 0.9\n[general]\nlive_config_reload = true\n",
])
def test_alacritty_general_hook_apply_restore_is_byte_exact(theme, plugin_factory, fake_home, original):
    target = fake_home / "alacritty.toml"
    target.write_bytes(original)
    bundled = load_plugin(paths.bundled_plugins_dir() / "alacritty")
    plugin = plugin_factory(hooks=[replace(bundled.hooks[0], target=str(target))])
    apply_plugin(theme, plugin)
    assert tomllib.loads(target.read_text())["general"]["import"] == [paths.contract(plugin.output_path)]
    applied = target.read_bytes()
    assert apply_plugin(theme, plugin, dry_run=True).diff == ""
    assert apply_plugin(theme, plugin).diff == ""
    assert target.read_bytes() == applied
    engine.restore()
    assert target.read_bytes() == original


@pytest.mark.parametrize("original", [
    b"background-color=#112233\n[app-name=test]\ntext-color=#ffffff\n",
    b"background-color=#112233",
    b"# raw=\xff\r\nbackground-color=#112233\r\n  [app-name=test]\r\n",
])
def test_before_section_hook_apply_restore_is_byte_exact(theme, plugin_factory, fake_home, original):
    target = fake_home / "mako.conf"
    target.write_bytes(original)
    hook = Hook(str(target), "include={output_abs}", position="before_section")
    plugin = plugin_factory(hooks=[hook])
    apply_plugin(theme, plugin)
    applied = target.read_bytes()
    if b"[app-name" in original:
        assert applied.index(b"include=") < applied.index(b"[app-name")
    assert apply_plugin(theme, plugin).diff == ""
    assert target.read_bytes() == applied
    engine.restore()
    assert target.read_bytes() == original


@pytest.mark.parametrize("dry_run", [False, True])
def test_hook_conflict_aborts_all_plugins_before_writes(theme, plugin_factory, fake_home, dry_run):
    target = fake_home / "alacritty.toml"
    target.write_bytes(b'[general]\nimport = ["user.toml"]\n')
    bundled = load_plugin(paths.bundled_plugins_dir() / "alacritty")
    good = plugin_factory("good")
    conflict = plugin_factory("conflict", hooks=[replace(bundled.hooks[0], target=str(target))])
    before = {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()}
    before_paths = set(fake_home.rglob("*"))
    with pytest.raises(engine.ApplyAborted, match=r"conflict: .*alacritty\.toml: .*conflict"):
        engine.apply(theme, plugins={p.id: p for p in (good, conflict)}, config=Config(), dry_run=dry_run)
    assert {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()} == before
    assert set(fake_home.rglob("*")) == before_paths


@pytest.mark.parametrize("dry_run", [False, True])
def test_old_hook_requirement_aborts_before_writes(theme, plugin_factory, fake_home, dry_run):
    target = fake_home / "mako.conf"
    target.write_bytes(b"background-color=#112233")
    hook = Hook(str(target), "include={output_abs}",
                requires=HookRequirement("mako --version", "1.9", "mako 1.9 or newer is required"))
    plugin = plugin_factory(hooks=[hook])
    good = plugin_factory("good")
    calls = []

    def runner(command, timeout):
        calls.append((command, timeout))
        return 0, "mako version 1.8.0"

    before = {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()}
    before_paths = set(fake_home.rglob("*"))
    with pytest.raises(engine.ApplyAborted, match=r"test: .*mako\.conf: mako 1\.9 or newer"):
        engine.apply(theme, plugins={p.id: p for p in (good, plugin)}, config=Config(),
                     dry_run=dry_run, runner=runner)
    assert calls == [("mako --version", 5.0)]
    assert {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()} == before
    assert set(fake_home.rglob("*")) == before_paths


@pytest.mark.parametrize("dry_run", [False, True])
def test_hook_warnings_survive_preflight_and_reload(theme, plugin_factory, fake_home, dry_run):
    target = fake_home / "config"
    target.write_bytes(b"user setting\n")
    replacement = fake_home / "replace.conf"
    replacement.write_bytes(b"original")
    hook = Hook(str(target), "include {output}",
                requires=HookRequirement("app --version", "1.9", "upgrade app for include support"),
                warn_if=[HookWarning(r"^user setting$", "user setting overrides hue")])
    plugin = plugin_factory(hooks=[hook, Hook(str(replacement), "", mode="replace")])
    calls = []

    def runner(command, timeout):
        calls.append((command, timeout))
        return 127, "not found"

    result = apply_plugin(theme, plugin, dry_run=dry_run, runner=runner)
    assert calls == [("app --version", 5.0)]
    assert "could not verify hook requirement" in result.results[0].message
    assert "upgrade app for include support" in result.results[0].message
    assert "user setting overrides hue" in result.results[0].message
    assert "replace mode" in result.results[0].message
    if dry_run:
        assert target.read_bytes() == b"user setting\n"
        assert replacement.read_bytes() == b"original"
        assert not paths.hue_state_dir().exists()
    else:
        engine.restore()
        assert target.read_bytes() == b"user setting\n"
        assert replacement.read_bytes() == b"original"


def test_reapply_relocates_existing_hook_and_remains_idempotent(theme, plugin_factory, fake_home):
    target = fake_home / "alacritty.toml"
    original = b"# original without newline"
    target.write_bytes(original)
    bundled = load_plugin(paths.bundled_plugins_dir() / "alacritty")
    hook = replace(bundled.hooks[0], target=str(target), position="end")
    plugin = plugin_factory(hooks=[hook])
    apply_plugin(theme, plugin)
    target.write_bytes(target.read_bytes() + b"\n[general]\nlive_config_reload = true\n")
    apply_plugin(theme, plugin)
    applied = target.read_bytes()
    assert applied.index(b"[general]") < applied.index(b"# >>> hue >>>")
    assert b"\nimport = [" in applied and b"general.import" not in applied
    assert tomllib.loads(applied.decode())["general"]["import"] == [paths.contract(plugin.output_path)]
    assert apply_plugin(theme, plugin, dry_run=True).diff == ""
    assert apply_plugin(theme, plugin).diff == ""
    assert target.read_bytes() == applied
    assert applied.count(b"# >>> hue >>>") == 1
    engine.restore()
    assert target.read_bytes() == original + b"\n[general]\nlive_config_reload = true\n"


@pytest.mark.parametrize("created", [False, True])
@pytest.mark.parametrize("mutation", ["content", "symlink", "parent_symlink"])
def test_pending_recovery_preserves_later_user_changes(theme, plugin_factory, fake_home, monkeypatch,
                                                     created, mutation):
    target = fake_home / "app" / "config"
    target.parent.mkdir()
    if not created:
        target.write_bytes(b"original")
    plugin = plugin_factory(hooks=[Hook(str(target), "include {output}")])
    save = engine._json_write

    def fail_state_save(path, value):
        if path == paths.hooks_state_path():
            raise OSError("injected hooks state failure")
        save(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_json_write", fail_state_save)
        with pytest.raises(OSError, match="injected"):
            apply_plugin(theme, plugin)
    applied = target.read_bytes()
    output = plugin.output_path.read_bytes()
    pending = paths.hooks_state_path().with_name("hooks.pending.json")
    pending_bytes = pending.read_bytes()
    unrelated = fake_home / "unrelated"
    if mutation == "content":
        target.write_bytes(applied + b"user setting\n")
    elif mutation == "symlink":
        unrelated.write_bytes(b"unrelated setting\n")
        target.unlink()
        target.symlink_to(unrelated)
    else:
        unrelated.mkdir()
        (unrelated / "config").write_bytes(b"unrelated setting\n")
        target.parent.rename(fake_home / "saved-app")
        target.parent.symlink_to(unrelated, target_is_directory=True)
    changed = target.read_bytes()
    with pytest.raises(engine.ApplyAborted, match="recovery conflict"):
        engine.restore()
    assert target.read_bytes() == changed
    assert plugin.output_path.read_bytes() == output
    assert pending.read_bytes() == pending_bytes
    if mutation == "symlink":
        assert target.is_symlink()
        assert unrelated.read_bytes() == b"unrelated setting\n"
        target.unlink()
        target.write_bytes(applied)
    elif mutation == "parent_symlink":
        assert target.parent.is_symlink()
        assert (unrelated / "config").read_bytes() == b"unrelated setting\n"
        target.parent.unlink()
        (fake_home / "saved-app").rename(target.parent)
    else:
        target.write_bytes(applied)
    engine.restore()
    assert not pending.exists()
    if created:
        assert not target.exists()
    else:
        assert target.read_bytes() == b"original"


def test_undo_render_failure_does_not_remove_introduced_plugins(theme, plugin_factory, fake_home,
                                                              monkeypatch):
    first, second = plugin_factory("first"), plugin_factory("second")
    plugins = {p.id: p for p in (first, second)}
    monkeypatch.setattr(engine, "configured_plugins", lambda cfg: plugins)
    engine.apply(theme, only=[first.id], plugins=plugins, config=Config())
    later = replace(theme, name="Later", colors={**theme.colors, "background": "#abcdef"})
    engine.apply(later, only=[second.id], plugins=plugins, config=Config())
    template = first.template_path.read_text()
    first.template_path.write_text("{{ nonexistent }}")
    before = {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()}
    before_paths = set(fake_home.rglob("*"))
    with pytest.raises(engine.ApplyAborted, match="nonexistent"):
        engine.undo()
    assert {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()} == before
    assert set(fake_home.rglob("*")) == before_paths
    assert set(engine._state()["plugins"]) == {first.id, second.id}
    first.template_path.write_text(template)
    engine.undo()
    assert not second.output_path.exists()
    assert not second.hook_target(second.hooks[0]).exists()


@pytest.mark.parametrize("mode", ["include", "replace"])
@pytest.mark.parametrize("created", [False, True])
def test_interrupted_undo_recovers_plugin_removals(theme, plugin_factory, fake_home, monkeypatch,
                                                mode, created):
    target = fake_home / "second.conf"
    if not created:
        target.write_bytes(b"original")
    first = plugin_factory("first")
    second = plugin_factory("second", hooks=[Hook(str(target), "include {output}", mode=mode)])
    plugins = {p.id: p for p in (first, second)}
    monkeypatch.setattr(engine, "configured_plugins", lambda cfg: plugins)
    engine.apply(theme, only=[first.id], plugins=plugins, config=Config())
    engine.apply(replace(theme, name="Later"), only=[second.id], plugins=plugins, config=Config())
    before = {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()}
    before_paths = set(fake_home.rglob("*"))
    save = engine._json_write

    def fail_state_save(path, value):
        if path == paths.hooks_state_path():
            raise OSError("injected hooks state failure")
        save(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_json_write", fail_state_save)
        with pytest.raises(OSError, match="injected"):
            engine.undo()
    pending = paths.hooks_state_path().with_name("hooks.pending.json")
    assert pending.exists()
    assert not second.output_path.exists()
    # Recover without carrying out another operation after the rollback.
    with pytest.raises(ValueError, match="unknown applied"):
        engine.restore(["not-applied"])
    assert not pending.exists()
    assert {p: p.read_bytes() for p in fake_home.rglob("*") if p.is_file()} == before
    assert set(fake_home.rglob("*")) == before_paths
    assert target.is_symlink() == (mode == "replace")
    assert set(engine._state()["plugins"]) == {first.id, second.id}
