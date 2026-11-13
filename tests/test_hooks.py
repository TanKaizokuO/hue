"""Declarative hook placement and command requirements, without filesystem writes."""
from dataclasses import replace
import subprocess
import tomllib

import pytest

from hue.core import paths
from hue.core.hooks import HookConflict, check_requirement, plan_insertion
from hue.core.plugins import Hook, HookPlace, HookRequirement, HookWarning, load_plugin


def bundled(ident):
    plugin = load_plugin(paths.bundled_plugins_dir() / ident)
    return plugin, plugin.hooks[0]


def place(data, hook):
    insertion = plan_insertion(data, hook, lambda line: line.format(output="/theme.toml"))
    prefix = data[:insertion.offset]
    separator = b"\n" if prefix and not prefix.endswith(b"\n") else b""
    block = (f"{hook.comment} >>> hue >>>\n{insertion.line}\n"
             f"{hook.comment} <<< hue <<<\n").encode()
    return prefix + separator + block + data[insertion.offset:], insertion


@pytest.mark.parametrize("data,expected_offset,expected_line", [
    (b'live_config_reload = true\n', 0, 'general.import = ["/theme.toml"]'),
    (b'[general]\nlive_config_reload = true\n', 10, 'import = ["/theme.toml"]'),
    (b'# caf\xc3\xa9\r\n[general] # settings\r\nlive_config_reload = true\r\n',
     31, 'import = ["/theme.toml"]'),
    (b'[general]', 9, 'import = ["/theme.toml"]'),
    (b'[window]\nopacity = 0.9\n[general]\nlive_config_reload = true\n',
     33, 'import = ["/theme.toml"]'),
])
def test_alacritty_placement_produces_valid_toml(data, expected_offset, expected_line):
    _, hook = bundled("alacritty")
    output, insertion = place(data, hook)
    assert insertion.offset == expected_offset
    assert insertion.line == expected_line
    assert tomllib.loads(output.decode())["general"]["import"] == ["/theme.toml"]


@pytest.mark.parametrize("data", [
    b'import = ["user.toml"]\n',
    b'general.import = ["user.toml"]\n',
    b'[general]\n# keep this\nimport = ["user.toml"]\n',
    b'[general]\nimport = [\n "user.toml",\n]\n',
    b'"import" = ["user.toml"]\n',
    b'["general"]\n"import" = ["user.toml"]\n',
])
def test_alacritty_refuses_existing_import(data):
    _, hook = bundled("alacritty")
    with pytest.raises(HookConflict, match="conflict.*import"):
        place(data, hook)


def test_alacritty_import_in_another_table_is_not_a_conflict():
    _, hook = bundled("alacritty")
    output, _ = place(b'[example]\nimport = ["other.toml"]\n', hook)
    assert tomllib.loads(output.decode())["example"]["import"] == ["other.toml"]


def test_alacritty_warns_about_local_colours():
    _, hook = bundled("alacritty")
    _, insertion = place(b'[colors.primary]\nbackground = "#000000"\n', hook)
    assert insertion.warnings == ["your [colors] section overrides hue's colours"]


@pytest.mark.parametrize("quote", ['"""', "'''"])
def test_alacritty_multiline_binding_text_is_not_a_general_table(quote):
    _, hook = bundled("alacritty")
    data = ('[keyboard]\nbindings = [{ key = "G", chars = ' + quote
            + '\n[general]\n' + quote + ' }]\n').encode()
    output, insertion = place(data, hook)
    assert insertion.offset == 0
    parsed = tomllib.loads(output.decode())
    assert parsed["general"]["import"] == ["/theme.toml"]
    assert parsed["keyboard"]["bindings"][0]["chars"] == "[general]\n"


def test_alacritty_commented_general_table_does_not_change_placement():
    _, hook = bundled("alacritty")
    output, insertion = place(b'# [general]\n[window]\nopacity = 0.9\n', hook)
    assert insertion.offset == 0
    assert tomllib.loads(output.decode())["general"]["import"] == ["/theme.toml"]


@pytest.mark.parametrize("quote", ['"""', "'''"])
def test_alacritty_import_and_colours_inside_multiline_string_are_not_rules(quote):
    _, hook = bundled("alacritty")
    data = ('message = ' + quote + '\nimport = ["user.toml"]\n[general]\n'
            + 'import = ["another.toml"]\n[colors.primary]\n' + quote + '\n').encode()
    output, insertion = place(data, hook)
    assert insertion.offset == 0
    assert insertion.warnings == []
    assert tomllib.loads(output.decode())["general"]["import"] == ["/theme.toml"]


@pytest.mark.parametrize("value", [
    '"conflict # [general]"',
    "'conflict # [general]'",
    r'"escaped \" conflict"',
    r'"""escaped \""" conflict"""',
    '""""conflict""""',
    "''''conflict''''",
])
def test_toml_patterns_ignore_string_values_but_keep_real_headers(value):
    hook = Hook("~/config.toml", "fallback", position="before_section",
                place=[HookPlace(r"conflict", "wrong")], refuse_if=[r"conflict"],
                warn_if=[HookWarning(r"conflict", "wrong")])
    data = ('message = ' + value + '\n[real]\n').encode()
    tomllib.loads(data.decode())
    insertion = plan_insertion(data, hook, str)
    assert insertion.offset == data.index(b'[real]')
    assert insertion.line == "fallback"
    assert insertion.warnings == []


def test_toml_multiline_string_does_not_hide_a_later_real_general_table():
    _, hook = bundled("alacritty")
    data = b'message = """\n[general]\n"""\n[general]\nlive_config_reload = true\n'
    output, insertion = place(data, hook)
    assert insertion.offset == data.rindex(b'[general]') + len(b'[general]\n')
    assert tomllib.loads(output.decode())["general"]["import"] == ["/theme.toml"]


def test_toml_multiline_string_does_not_hide_a_later_import_conflict():
    _, hook = bundled("alacritty")
    data = b'message = """\n[general]\n"""\n[general]\nimport = ["user.toml"]\n'
    with pytest.raises(HookConflict, match="conflict"):
        place(data, hook)


def test_toml_hue_marker_text_inside_string_is_preserved():
    _, hook = bundled("alacritty")
    data = b'message = """\n# >>> hue >>>\n[general]\n# <<< hue <<<\n"""\n'
    insertion = plan_insertion(data, hook, lambda line: line.format(output="/theme.toml"))
    assert insertion.offset == 0
    assert insertion.line == 'general.import = ["/theme.toml"]'


@pytest.mark.parametrize("ident", ["foot", "mako"])
def test_ini_rule_patterns_ignore_hash_and_semicolon_comment_lines(ident):
    _, hook = bundled(ident)
    hook = replace(hook, refuse_if=[r"conflict"],
                   place=[HookPlace(r"conflict", "wrong")],
                   warn_if=[HookWarning(r"conflict", "wrong")])
    data = b" # conflict [colors]\n  ; conflict [colors-light]\nfont=O'Reilly\n[real]\n"
    insertion = plan_insertion(data, hook, str)
    assert insertion.offset == data.index(b'[real]')
    assert insertion.line == hook.line
    assert insertion.warnings == []


@pytest.mark.parametrize("data,offset", [
    (b'background-color=#112233\n[app-name=test]\ntext-color=#ffffff\n', 25),
    (b'background-color=#112233', 24),
    (b'background-color=#112233\n  [app-name=test]\n', 25),
    (b'', 0),
])
def test_mako_include_follows_global_options_before_criteria(data, offset):
    _, hook = bundled("mako")
    output, insertion = place(data, hook)
    assert insertion.offset == offset
    assert output.index(b'include=/theme.toml') > output.find(b'background-color')
    if b'[app-name' in output:
        assert output.index(b'include=/theme.toml') < output.index(b'[app-name')


@pytest.mark.parametrize("section", ["colors", "colors-dark", "colors-light"])
def test_foot_warns_that_local_colour_sections_override_theme(section):
    _, hook = bundled("foot")
    data = f'font=monospace\n[{section}]\nbackground=000000\n'.encode()
    _, insertion = place(data, hook)
    assert insertion.offset == 15
    assert insertion.warnings == ["your [colors] section overrides hue's colours"]


def test_matching_ignores_existing_hue_blocks_and_preserves_byte_offsets():
    hook = Hook("~/config", "fallback", position="before_section",
                place=[HookPlace(r"^anchor$", "selected")], refuse_if=[r"conflict"],
                warn_if=[HookWarning(r"warning", "should not appear")])
    data = b'# >>> hue >>>\nanchor\nconflict\nwarning\n[hidden]\n# <<< hue <<<\n# caf\xc3\xa9\n[visible]\n'
    insertion = plan_insertion(data, hook, str)
    assert insertion.offset == data.index(b'[visible]')
    assert insertion.line == "fallback"
    assert insertion.warnings == []


def test_placement_rules_are_ordered_and_end_at_line_boundary():
    hook = Hook("~/config", "fallback", place=[
        HookPlace("later", "first {output}"), HookPlace("earlier", "second")])
    data = b'earlier\nlater # comment\nnext\n'
    insertion = plan_insertion(data, hook, lambda line: line.format(output="theme"))
    assert insertion.offset == 24
    assert insertion.line == "first theme"


@pytest.mark.parametrize("position,offset", [("start", 0), ("end", 11)])
def test_legacy_positions_and_formatting_are_unchanged(position, offset):
    insertion = plan_insertion(b'unchanged\n\n', Hook("~/config", "include", position=position), str)
    assert insertion.offset == offset
    assert insertion.line == "include"
    assert insertion.warnings == []


@pytest.mark.parametrize("output", ["mako version 1.8.0", "mako v1.0", "1.8.99"])
def test_requirement_refuses_old_version(output):
    _, hook = bundled("mako")
    with pytest.raises(HookConflict, match="mako 1.9 or newer"):
        check_requirement(hook, lambda command, timeout: (0, output))


@pytest.mark.parametrize("output", ["mako version 1.9", "mako v1.9.0", "mako 1.10.2", "mako 2.0"])
def test_requirement_accepts_supported_versions(output):
    _, hook = bundled("mako")
    calls = []

    def runner(command, timeout):
        calls.append((command, timeout))
        return 0, output

    assert check_requirement(hook, runner) is None
    assert calls == [("mako --version", 5.0)]


@pytest.mark.parametrize("code,output", [(127, "not found"), (0, "unknown"), (1, "mako 1.8.0")])
def test_requirement_warns_when_version_cannot_be_established(code, output):
    _, hook = bundled("mako")
    warning = check_requirement(hook, lambda command, timeout: (code, output))
    assert "could not verify" in warning
    assert "mako --version" in warning


@pytest.mark.parametrize("error", [FileNotFoundError("mako"), subprocess.TimeoutExpired("mako", 5)])
def test_requirement_warns_on_runner_failure(error):
    _, hook = bundled("mako")

    def runner(command, timeout):
        raise error

    assert "could not verify" in check_requirement(hook, runner)


def test_requirement_is_optional_and_zero_pads_versions():
    def never_run(command, timeout):
        pytest.fail("a hook without a requirement must not run commands")

    hook = Hook("~/config", "include")
    assert check_requirement(hook, never_run) is None
    hook = replace(hook, requires=HookRequirement("app --version", "1.9.0", "upgrade"))
    assert check_requirement(hook, lambda command, timeout: (0, "app 1.9")) is None
