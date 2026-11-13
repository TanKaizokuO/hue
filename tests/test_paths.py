import pytest

from hue.core import paths
from hue.core.config import Config, load_config, save_config
from hue.core.palette import load_theme, save_theme


@pytest.mark.parametrize("kind,variable", [("theme", "XDG_DATA_HOME"), ("config", "XDG_CONFIG_HOME")])
def test_save_rejects_external_xdg_directory(kind, variable, theme, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    monkeypatch.setenv(variable, str(outside))

    with pytest.raises(paths.UnsafePathError, match="outside \\$HOME"):
        save_theme(theme) if kind == "theme" else save_config(Config())

    assert not outside.exists()


@pytest.mark.parametrize("kind,variable", [("theme", "XDG_DATA_HOME"), ("config", "XDG_CONFIG_HOME")])
@pytest.mark.parametrize("target_exists", [True, False])
def test_save_rejects_symlinked_parent_outside_home(kind, variable, target_exists, theme, fake_home, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    if target_exists:
        outside.mkdir()
    link = fake_home / "linked"
    link.symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv(variable, str(link / "nested"))

    with pytest.raises(paths.UnsafePathError, match="outside \\$HOME"):
        save_theme(theme) if kind == "theme" else save_config(Config())

    assert not (outside / "nested").exists()


def test_normal_saves_write_under_home(theme, fake_home):
    cfg = Config(disabled=["example"])
    save_config(cfg)
    slug = save_theme(theme)

    assert load_config() == cfg
    assert load_theme(slug) == theme
    assert (fake_home / ".config/hue/config.toml").is_file()
    assert (fake_home / ".local/share/hue/themes" / slug / "theme.json").is_file()


def test_resolves_home_and_existing_ancestors(fake_home, tmp_path, monkeypatch):
    home_link = tmp_path / "home-link"
    home_link.symlink_to(fake_home, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home_link))
    target = fake_home / "inside"
    target.mkdir()
    (fake_home / "link").symlink_to(target, target_is_directory=True)

    assert paths.ensure_writable_under_home(home_link / "link/new/file") == target / "new/file"
