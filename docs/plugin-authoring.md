# Authoring hue plugins

A plugin describes detection, one generated output, optional config hooks and a reload action. Bundled plugins live in `hue/plugins/<id>/`; install personal plugins in `$XDG_DATA_HOME/hue/plugins/<id>/` (default `~/.local/share/hue/plugins/<id>/`). A user plugin with the same ID overrides the bundled plugin. Each directory contains `manifest.toml` and `template.j2`; `preview.svg` is optional.

## Worked example: kitty

`manifest.toml`:

```toml
id = "kitty"
name = "kitty"
tier = 1

[detect]
binaries = ["kitty"]
configs = ["$XDG_CONFIG_HOME/kitty/kitty.conf"]

[output]
path = "$XDG_CONFIG_HOME/hue/out/kitty.conf"

[hook]
target = "$XDG_CONFIG_HOME/kitty/kitty.conf"
line = "include {output}"
position = "end"
create_if_missing = true
mode = "include"
comment = "#"

[reload]
strategy = "signal"
command = "pkill -USR1 -x kitty"
process = "kitty"
timeout = 5.0
note = "Running windows recolour immediately."
```

`template.j2`:

```jinja
background {{ background | hex }}
foreground {{ foreground | hex }}
selection_background {{ colors.accent | hex }}
{% for color in ansi %}color{{ loop.index0 }} {{ color | hex }}
{% endfor %}
```

When the binary exists on `PATH` **or** the config exists, hue detects the plugin. It renders the managed output, then inserts a marked include in `kitty.conf` once:

```text
# >>> hue >>>
include ~/.config/hue/out/kitty.conf
# <<< hue <<<
```

## Manifest reference

Paths support `~`, `$HOME`, `$XDG_CONFIG_HOME`, `$XDG_DATA_HOME`, `$XDG_STATE_HOME` and other environment variables. Unset XDG variables use their usual defaults. Writes must stay under `$HOME`.

### Top level

| Field | Meaning |
| --- | --- |
| `id` | Plugin identifier; user plugins override bundled plugins with the same ID. |
| `name` | Display name. |
| `tier` | Integer ordering/category: 1 any desktop, 2 tiling Wayland, 3 desktop accents. |
| `warning` | Optional visible warning, particularly important for replace-mode plugins. |

### `[detect]` and `[output]`

| Field | Meaning |
| --- | --- |
| `detect.binaries` | List of executable names; any one found on `PATH` detects the app. |
| `detect.configs` | List of config paths; any existing file also detects the app. |
| `output.path` | Path of the managed rendered output; hue overwrites it on apply. |

### Hooks

Use a single `[hook]` table, multiple `[[hook]]` tables for multiple targets sharing the output, or omit hooks for an output-only plugin.

| Field | Meaning |
| --- | --- |
| `target` | App config path to hook or replace. |
| `line` | Config line inserted in include mode. `{output}` is the output path contracted to `~` when under home; `{output_abs}` is the expanded absolute output path. |
| `position` | `end` (default), `start`, or `before_section` (before the first line beginning with optional whitespace and `[`, otherwise at EOF). |
| `create_if_missing` | Create a missing target when true (default); otherwise leave it alone. |
| `mode` | `include` (default) or `replace`. |
| `comment` | Marker comment prefix, default `#`. |
| `comment_end` | Optional marker comment suffix, default empty; useful for block-comment syntaxes. |
| `place` | Optional ordered array of `{after, line}` rules; first matching regex inserts its line immediately after the matched header's line, overriding `position` and `line`. |
| `refuse_if` | Optional array of regexes; any match refuses apply before files are written. |
| `warn_if` | Optional array of `{pattern, message}` rules; matching messages appear in the apply result. |
| `requires` | Optional `{command, min_version, message}` table; a known older version refuses apply with `message`. |

For example, `comment = "/*"` and `comment_end = "*/"` produce `/* >>> hue >>> */` and `/* <<< hue <<< */`. For multiple hook targets:

```toml
[[hook]]
target = "$XDG_CONFIG_HOME/example/config"
line = "include {output}"

[[hook]]
target = "$XDG_CONFIG_HOME/example/other.conf"
line = "include {output_abs}"
position = "start"
```

**Replace mode is destructive without recovery:** hue backs up the original target before replacing it with a symlink to the managed output. Declare a clear top-level `warning` so the UI can warn users. Prefer include mode whenever the app supports it. Restore removes hue's changes and restores the backup.

#### Conditional placement and compatibility

Regexes use Python multiline syntax against target text **outside hue marker blocks**; invalid regexes fail manifest loading. Placement-rule lines accept the same placeholders as `hook.line`. `before_section` keeps includes in an INI main/global section after existing global options:

```toml
[hook]
target = "$XDG_CONFIG_HOME/example/config"
line = "include={output}"
position = "before_section"
refuse_if = ['^[ \t]*include[ \t]*=']

[[hook.place]]
after = '^[ \t]*\[general\][ \t]*$'
line = "include={output_abs}"

[[hook.warn_if]]
pattern = '^[ \t]*\[colors\]'
message = "your [colors] section overrides hue's colours"

[hook.requires]
command = "example --version"
min_version = "1.9"
message = "example 1.9 or newer is required for includes."
```

Requirements run during preflight, including dry-run, with a five-second timeout. The minimum is a dotted numeric version; reported versions are compared numerically (`1.10` is newer than `1.9`). A missing/failed command or unparseable version permits apply but emits a warning. A detected older version aborts before any config or generated output is written.

Bundled Alacritty inserts `import` directly after an existing `[general]` header, otherwise prepends `general.import`; existing user imports are conflicts. Foot and mako includes follow global settings before the first section. Foot's local `[colors]`, `[colors-dark]` and `[colors-light]` sections, and Alacritty's local `[colors...]` tables, still override imported colours and produce warnings. Mako includes require mako 1.9 or newer.

### `[reload]`

| Field | Meaning |
| --- | --- |
| `strategy` | `signal`, `command`, `restart`, or `none` (default). |
| `command` | Shell command to perform the selected reload, e.g. `pkill -USR1 -x kitty`. |
| `fallback` | Optional shell command attempted if the primary reload fails, e.g. a Waybar restart. |
| `process` | Optional exact process name; if `pgrep -x` finds no such process, reload is skipped successfully. |
| `note` | User-facing description of reload behaviour; default empty. |
| `timeout` | Command timeout in seconds; default `5.0`. |

`signal` sends a signal via the specified command; `command` runs an app's reload command; `restart` runs a restart command; `none` does not reload. A failed reload is reported without rolling back the applied files. `HUE_NO_RELOAD=1` skips reloads.

## Templates

Templates use Jinja2 with strict undefined variables, no autoescaping and preserved trailing newlines. Available context:

- `name`, `mode`, `wallpaper`.
- `colors`: `background`, `surface`, `surface_alt`, `foreground`, `muted`, `accent`, `accent_fg`, `border`, `error`, `warning`, `success`, and `ansi` (a list of 16 colours).
- Each named colour is also available at top level, as are `ansi` and `color0` through `color15`.

Filters accept a colour and return:

| Filter | Example | Result |
| --- | --- | --- |
| `hex` | `{{ '#aabbcc' \| hex }}` | `#aabbcc` |
| `rgb` | `{{ '#aabbcc' \| rgb }}` | `rgb(170, 187, 204)` |
| `rgba(alpha)` | `{{ '#aabbcc' \| rgba(0.5) }}` | `rgba(170, 187, 204, 0.5)` |
| `strip_hash` | `{{ '#aabbcc' \| strip_hash }}` | `aabbcc` |
| `lighten(n)` | `{{ background \| lighten(10) }}` | Colour with HSL lightness increased by 10 percentage points. |
| `darken(n)` | `{{ foreground \| darken(10) }}` | Colour with HSL lightness decreased by 10 percentage points. |

## Pull request checklist

- [ ] The manifest detects the app and documents its hook, reload behaviour and limitations.
- [ ] Generated output is hue-managed; hooks use the app's comment syntax and preserve user config.
- [ ] Every replace-mode hook has a visible warning and restores the original from backup.
- [ ] Bundled plugins have a golden-file render test; review intentional golden changes with `HUE_UPDATE_GOLDEN=1 pytest tests/test_golden.py`.
- [ ] Tests use the fixture home and never reload or signal real processes.
- [ ] Documentation and supported-app information are updated where needed.
