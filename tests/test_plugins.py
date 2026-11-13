from pathlib import Path

import pytest

from hue.core import paths
from hue.core.config import Config, enabled, load_config, save_config
from hue.core.plugins import PluginError, detected, discover, is_detected, load_plugin


BASE = '''id = "{id}"
name = "{name}"
tier = {tier}
[detect]
binaries = ["example-app"]
configs = ["$XDG_CONFIG_HOME/example/config"]
[output]
path = "$XDG_CONFIG_HOME/hue/out/example.conf"
'''
HOOK = '''
[hook]
target = "$XDG_CONFIG_HOME/example/config"
line = "include {output} {output_abs}"
'''


def make_plugin(root: Path, ident="example", tier=1, extra=HOOK, name=None):
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.toml").write_text(
        BASE.format(id=ident, name=name or ident, tier=tier) + extra, encoding="utf-8"
    )
    (root / "template.j2").write_text("{{ background }}\n", encoding="utf-8")
    return root


def test_load_hook_table_and_array(tmp_path):
    plugin = load_plugin(make_plugin(tmp_path / "table"))
    assert len(plugin.hooks) == 1
    assert plugin.hooks[0].position == "end"
    assert plugin.hooks[0].mode == "include"
    array = '''
[[hook]]
target = "~/one"
line = "include {output}"
[[hook]]
target = "~/two"
line = "include {output_abs}"
position = "start"
mode = "replace"
'''
    plugin = load_plugin(make_plugin(tmp_path / "array", extra=array))
    assert [hook.target for hook in plugin.hooks] == ["~/one", "~/two"]
    assert plugin.hooks[1].position == "start"
    assert plugin.hooks[1].mode == "replace"
    assert load_plugin(make_plugin(tmp_path / "empty", extra="")).hooks == []


def test_load_hook_placement_rules_and_requirement(tmp_path):
    extra = HOOK + '''
position = "before_section"
refuse_if = ['^import\\s*=']
[[hook.place]]
after = '^\\[general\\]$'
line = "import {output_abs}"
[[hook.warn_if]]
pattern = '^\\[colors'
message = "local colours override hue"
[hook.requires]
command = "example --version"
min_version = "1.9"
message = "upgrade example"
'''
    hook = load_plugin(make_plugin(tmp_path / "rules", extra=extra)).hooks[0]
    assert hook.position == "before_section"
    assert hook.refuse_if == [r"^import\s*="]
    assert hook.place[0].after == r"^\[general\]$"
    assert hook.place[0].line == "import {output_abs}"
    assert hook.warn_if[0].message == "local colours override hue"
    assert hook.requires.command == "example --version"
    assert hook.requires.min_version == "1.9"


@pytest.mark.parametrize("extra", [
    'refuse_if = ["["]\n',
    'refuse_if = "import"\n',
    'place = "invalid"\n',
    'place = [1]\n',
    '[[hook.place]]\nafter = "["\nline = "include"\n',
    '[[hook.place]]\nafter = "ok"\nline = "{unknown}"\n',
    '[[hook.place]]\nafter = "ok"\nline = 1\n',
    '[[hook.place]]\nafter = "ok"\nline = "include"\nextra = true\n',
    'warn_if = {}\n',
    '[[hook.warn_if]]\npattern = "["\nmessage = "warning"\n',
    '[[hook.warn_if]]\npattern = "ok"\nmessage = false\n',
    '[hook.requires]\ncommand = "version"\nmin_version = "latest"\nmessage = "upgrade"\n',
    '[hook.requires]\ncommand = "version"\nmin_version = 1.9\nmessage = "upgrade"\n',
    '[hook.requires]\ncommand = ""\nmin_version = "1.9"\nmessage = "upgrade"\n',
    '[hook.requires]\ncommand = "version"\nmin_version = "1.9"\n',
])
def test_invalid_hook_rules_fail_at_manifest_load(tmp_path, extra):
    with pytest.raises(PluginError):
        load_plugin(make_plugin(tmp_path / "bad", extra=HOOK + extra))


def test_missing_resources_and_invalid_toml(tmp_path):
    root = tmp_path / "plugin"
    root.mkdir()
    with pytest.raises(PluginError):
        load_plugin(root)
    (root / "manifest.toml").write_text("bad = [")
    with pytest.raises(PluginError):
        load_plugin(root)
    (root / "manifest.toml").write_text(BASE.format(id="a", name="a", tier=1))
    with pytest.raises(PluginError, match="template"):
        load_plugin(root)


@pytest.mark.parametrize("tier,extra", [
    (0, HOOK), (4, HOOK),
    (1, HOOK + 'position = "middle"\n'),
    (1, HOOK + 'mode = "merge"\n'),
    (1, HOOK + '\n[reload]\nstrategy = "magic"\n'),
])
def test_invalid_enums(tmp_path, tier, extra):
    with pytest.raises(PluginError):
        load_plugin(make_plugin(tmp_path / "bad", tier=tier, extra=extra))


def test_discover_override_errors_and_order(tmp_path):
    bundled, user = tmp_path / "bundled", tmp_path / "user"
    make_plugin(bundled / "a", "a", tier=1, name="bundled")
    make_plugin(bundled / "z", "z", tier=2)
    make_plugin(user / "a", "a", tier=3, name="user")
    make_plugin(user / "b", "b", tier=2)
    (user / "bad").mkdir()
    errors = []
    plugins = discover([bundled, user], errors)
    assert list(plugins) == ["b", "z", "a"]
    assert plugins["a"].name == "user"
    assert len(errors) == 1
    assert errors[0][0] == user / "bad"
    assert isinstance(errors[0][1], str)


def test_detection_binary_and_xdg_config(tmp_path, monkeypatch, fake_bin):
    plugin = load_plugin(make_plugin(tmp_path / "plugin"))
    assert not is_detected(plugin)
    fake_bin("example-app")
    assert is_detected(plugin)
    monkeypatch.setenv("PATH", str(tmp_path / "missing"))
    xdg = tmp_path / "custom-config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    config = xdg / "example/config"
    config.parent.mkdir(parents=True)
    config.write_text("")
    assert is_detected(plugin)
    assert detected({plugin.id: plugin}) == {plugin.id: plugin}
    assert plugin.hook_target(plugin.hooks[0]) == config


def test_hook_format_and_markers(tmp_path, fake_home):
    plugin = load_plugin(make_plugin(tmp_path / "plugin"))
    hook = plugin.hooks[0]
    absolute = fake_home / ".config/hue/out/example.conf"
    assert plugin.output_path == absolute
    assert plugin.hook_line(hook) == f"include ~/.config/hue/out/example.conf {absolute}"
    assert plugin.begin_marker(hook) == "# >>> hue >>>"
    assert plugin.end_marker(hook) == "# <<< hue <<<"
    hook.comment, hook.comment_end = "/*", "*/"
    assert plugin.begin_marker(hook) == "/* >>> hue >>> */"
    assert plugin.end_marker(hook) == "/* <<< hue <<< */"
    assert plugin.preview_path is None
    (plugin.root / "preview.svg").write_text("<svg/>")
    assert plugin.preview_path == plugin.root / "preview.svg"


def test_config_defaults_round_trip_and_filter():
    assert load_config() == Config()
    cfg = Config(disabled=["a", 'quoted"id'], wallpaper_dirs=["~/Images", "a\\b", "new\nline"],
                 plugin_dirs=["~/plugins", "é"])
    save_config(cfg)
    assert paths.config_file().is_file()
    assert load_config() == cfg
    assert enabled({"a": 1, "b": 2}, cfg) == {"b": 2}


def test_config_defaults_are_independent():
    first = Config()
    first.disabled.append("example")
    first.wallpaper_dirs.append("~/extra")
    assert Config() == load_config()


def test_invalid_config_type():
    path = paths.config_file()
    path.parent.mkdir(parents=True)
    path.write_text('disabled = "example"\n')
    with pytest.raises(ValueError):
        load_config()
