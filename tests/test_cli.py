"""CLI behaviour against isolated homes and a user-installed plugin."""
import pytest
from PIL import Image

from hue import cli
from hue.core import apply, config, palette, paths


@pytest.fixture
def allow_mutation(monkeypatch):
    # Tests may run as root in containers; all paths still point to fake_home.
    monkeypatch.setattr(apply, "ensure_safe", lambda: None)


@pytest.fixture
def user_plugin(fake_home):
    root = paths.user_plugins_dir() / "testapp"
    root.mkdir(parents=True)
    (root / "manifest.toml").write_text('''\
id = "testapp"
name = "Test App"
tier = 1
[detect]
configs = ["$XDG_CONFIG_HOME/testapp/config"]
[output]
path = "$XDG_CONFIG_HOME/hue/out/testapp.conf"
[hook]
target = "$XDG_CONFIG_HOME/testapp/config"
line = "include {output}"
[reload]
strategy = "none"
''')
    (root / "template.j2").write_text("background={{ background }}\n")
    target = fake_home / ".config/testapp/config"
    target.parent.mkdir(parents=True)
    target.write_text("original configuration\n")
    return target


def test_generate_and_missing_image(tmp_path, capsys, allow_mutation):
    image = tmp_path / "sunset.png"
    Image.new("RGB", (16, 16), "#c88050").save(image)
    assert cli.main(["generate", str(image), "--name", "Sunset"]) == 0
    assert capsys.readouterr().out.strip() == "sunset"
    assert (paths.themes_dir() / "sunset" / "theme.json").is_file()
    assert cli.main(["generate", str(tmp_path / "missing.png")]) == 1
    assert "hue: error:" in capsys.readouterr().err


def test_preview_no_color(theme, capsys, monkeypatch):
    palette.save_theme(theme)
    monkeypatch.setenv("NO_COLOR", "1")
    assert cli.main(["preview", theme.slug]) == 0
    out = capsys.readouterr().out
    assert "\x1b[" not in out
    for color in [*theme.colors.values(), *theme.ansi]:
        assert color in out
    assert "PASS" in out


def test_apply_dry_run_and_restore(theme, user_plugin, capsys, allow_mutation):
    palette.save_theme(theme)
    original = user_plugin.read_bytes()
    before = {p.relative_to(paths.home()): p.read_bytes() for p in paths.home().rglob("*") if p.is_file()}
    assert cli.main(["apply", theme.slug, "--only", "testapp", "--dry-run"]) == 0
    assert "testapp" in capsys.readouterr().out
    after = {p.relative_to(paths.home()): p.read_bytes() for p in paths.home().rglob("*") if p.is_file()}
    assert before == after
    assert cli.main(["apply", theme.slug, "--only", "testapp"]) == 0
    assert "testapp: ok" in capsys.readouterr().out
    assert user_plugin.read_bytes() != original
    assert cli.main(["restore", "testapp"]) == 0
    assert "testapp: ok" in capsys.readouterr().out
    assert user_plugin.read_bytes() == original


def test_apply_errors_and_partial(theme, capsys, monkeypatch, allow_mutation):
    palette.save_theme(theme)
    assert cli.main(["apply", theme.slug, "--only", "unknown"]) == 1
    assert "hue: error:" in capsys.readouterr().err

    def abort(*args, **kwargs):
        raise apply.ApplyAborted("render failed")

    monkeypatch.setattr(apply, "apply", abort)
    assert cli.main(["apply", theme.slug]) == 3
    assert "render failed" in capsys.readouterr().err
    monkeypatch.setattr(apply, "apply", lambda *args, **kwargs: apply.ApplyResult(
        theme=theme.slug, results=[apply.PluginResult(id="testapp", status="reload_failed", message="failed")]
    ))
    assert cli.main(["apply", theme.slug]) == 2
    assert "testapp: reload_failed: failed" in capsys.readouterr().out


def test_list_undo_and_doctor(theme, user_plugin, capsys, monkeypatch, allow_mutation):
    palette.save_theme(theme)
    assert cli.main(["list"]) == 0
    assert theme.slug in capsys.readouterr().out
    assert cli.main(["list", "plugins"]) == 0
    output = capsys.readouterr().out
    assert "testapp\t1\tTest App\tyes\tyes" in output
    assert cli.main(["list", "detected"]) == 0
    assert "testapp" in capsys.readouterr().out
    assert cli.main(["undo"]) == 1
    assert "hue: error:" in capsys.readouterr().err

    def forbidden_reload(*args, **kwargs):
        pytest.fail("doctor reloaded without --reload")

    monkeypatch.setattr(apply, "reload_plugin", forbidden_reload)
    assert cli.main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "testapp: detected yes" in output
    assert str(user_plugin) in output


def test_configured_plugin_directory(user_plugin, fake_home, capsys):
    directory = fake_home / "extra-plugins"
    directory.mkdir()
    (paths.user_plugins_dir() / "testapp").rename(directory / "testapp")
    config.save_config(config.Config(plugin_dirs=["~/extra-plugins"]))

    assert cli.main(["list", "plugins"]) == 0
    assert "testapp\t1\tTest App\tyes\tyes" in capsys.readouterr().out
    assert cli.main(["list", "detected"]) == 0
    assert "testapp" in capsys.readouterr().out.splitlines()
    assert cli.main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "testapp: detected yes" in output
    assert str(user_plugin) in output

def test_doctor_reload_is_opt_in(monkeypatch, user_plugin, capsys, allow_mutation):
    calls = []
    monkeypatch.setattr(apply, "reload_plugin", lambda plugin: (calls.append(plugin.id) or (True, "tested")))
    assert cli.main(["doctor", "--reload"]) == 0
    assert "testapp" in calls
    assert "reload: ok: tested" in capsys.readouterr().out


def test_invalid_arguments_and_version(capsys):
    assert cli.main(["list", "invalid"]) == 1
    assert "hue: error:" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert "hue " in capsys.readouterr().out
