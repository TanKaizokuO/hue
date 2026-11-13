import pytest

from hue.core.palette import COLOR_KEYS
from hue.core.plugins import Detect, Plugin, Reload
from hue.core.render import RenderError, context, make_env, render


def make_plugin(tmp_path, template):
    (tmp_path / "template.j2").write_text(template, encoding="utf-8")
    return Plugin("test", "Test", 1, tmp_path, Detect(), "~/out", [], Reload())


def test_filters_exact_output(tmp_path):
    env = make_env(tmp_path)
    template = env.from_string(
        '{{ "#AbC" | hex }}|{{ "#AbC" | rgb }}|{{ "#AbC" | rgba(0.5) }}|'
        '{{ "#AbC" | strip_hash }}|{{ "#000000" | lighten(20) }}|'
        '{{ "#ffffff" | darken(20) }}\n'
    )
    assert template.render() == (
        "#aabbcc|rgb(170, 187, 204)|rgba(170, 187, 204, 0.5)|aabbcc|"
        "#333333|#cccccc\n"
    )
    assert env.autoescape is False


def test_context_includes_all_aliases(theme):
    ctx = context(theme)
    assert ctx["name"] == theme.name
    assert ctx["mode"] == theme.mode
    assert ctx["wallpaper"] == theme.wallpaper
    assert ctx["ansi"] == ctx["colors"]["ansi"] == theme.ansi
    for key in COLOR_KEYS:
        assert ctx[key] == ctx["colors"][key] == theme.colors[key]
    for index, color in enumerate(theme.ansi):
        assert ctx[f"color{index}"] == color


def test_render_strict_undefined_and_io_errors(tmp_path, theme):
    plugin = make_plugin(tmp_path, "{{ nonexistent }}")
    with pytest.raises(RenderError, match="nonexistent"):
        render(plugin, theme)
    plugin.template_path.unlink()
    with pytest.raises(RenderError):
        render(plugin, theme)


def test_render_template_and_trailing_newline(tmp_path, theme):
    plugin = make_plugin(tmp_path, "{{ name }}: {{ background }} {{ color15 }}\n")
    assert render(plugin, theme) == f"{theme.name}: {theme.colors['background']} {theme.ansi[15]}\n"
