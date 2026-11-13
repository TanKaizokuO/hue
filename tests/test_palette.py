import copy

import pytest

from hue.core.color import to_hsl
from hue.core.palette import (Theme, ThemeError, contrast_report, enforce_contrast,
                              list_themes, load_theme, save_theme)


def test_round_trip(theme_dict):
    assert Theme.from_dict(theme_dict).to_dict() == theme_dict


@pytest.mark.parametrize("mutation", ["missing", "hex", "ansi", "mode", "schema"])
def test_reject_invalid_themes(theme_dict, mutation):
    data = copy.deepcopy(theme_dict)
    if mutation == "missing":
        del data["colors"]["accent"]
    elif mutation == "hex":
        data["colors"]["accent"] = "not a color"
    elif mutation == "ansi":
        data["colors"]["ansi"].pop()
    elif mutation == "mode":
        data["mode"] = "other"
    else:
        data["schema"] = 2
    with pytest.raises(ThemeError):
        Theme.from_dict(data)


def test_save_load_list(theme, fake_home):
    slug = save_theme(theme)
    assert slug == "dusk-harbor"
    assert list_themes() == [slug]
    path = fake_home / ".local/share/hue/themes" / slug
    assert load_theme(slug) == theme
    assert load_theme(path) == theme
    assert load_theme(path / "theme.json") == theme
    with pytest.raises(ThemeError):
        load_theme("missing")


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_contrast_correction_preserves_hue(theme, mode):
    theme.mode = mode
    background = "#101010" if mode == "dark" else "#eeeeee"
    for key in ("background", "surface", "surface_alt"):
        theme.colors[key] = background
    bad = "#543c30" if mode == "dark" else "#c5aa9a"
    theme.colors["foreground"] = bad
    theme.colors["muted"] = bad
    theme.ansi[1:7] = [bad] * 6
    result = enforce_contrast(theme)
    assert all(check.ok for check in contrast_report(result))
    assert theme.colors["foreground"] == bad
    for value in (result.colors["foreground"], result.colors["muted"], *result.ansi[1:7]):
        delta = abs(to_hsl(value)[0] - to_hsl(bad)[0])
        assert min(delta, 360 - delta) < 1


@pytest.mark.parametrize(("mode", "background"), [("dark", "#ffffff"), ("light", "#000000")])
def test_contrast_chooses_background_not_mode(theme, mode, background):
    theme.mode = mode
    for key in ("background", "surface", "surface_alt"):
        theme.colors[key] = background
    theme.colors["foreground"] = background
    theme.colors["muted"] = background
    theme.ansi[1:7] = [background] * 6
    assert all(check.ok for check in contrast_report(enforce_contrast(theme)))


def test_impossible_contrast_raises(theme):
    theme.colors["background"] = "#000000"
    theme.colors["surface"] = "#777777"
    theme.colors["surface_alt"] = "#ffffff"
    with pytest.raises(ThemeError, match="foreground vs"):
        enforce_contrast(theme)
