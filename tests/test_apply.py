"""Apply/restore tests use only fixture HOME and injected reload runners."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from hue.core import apply as engine, paths
from hue.core.config import Config
from hue.core.plugins import Detect, Hook, Plugin, Reload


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
    monkeypatch.setattr(engine, "discover", lambda: {plugin.id: plugin})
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
