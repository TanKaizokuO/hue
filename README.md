# hue

hue turns a wallpaper into a colour theme and applies it to supported Linux apps: **detect → hook → reload → undo**. It combines a CLI with a GTK4/libadwaita GUI, keeping generated colours and changes to your existing configuration manageable and reversible.

Aether, pywal16, wallust, matugen and Gradience inspired this project. [Aether](https://github.com/bjarneo/aether) offers a GUI; pywal16, wallust and matugen generate palettes and templates; Gradience focused on libadwaita. hue focuses on the application layer across desktops, with detection, safe hooks, reloads and undo.

![hue: pick a wallpaper, review the generated palette and contrast, apply it to detected apps](docs/demo.gif)

## Install

- **Debian, Ubuntu and Linux Mint:** download the `.deb` from the project's GitHub releases and install it with `sudo apt install ./hue-theme_<version>_all.deb` (use the downloaded filename).
- **Arch Linux:** install the AUR package `hue-theme`, or `hue-theme-git` for the development version, using your preferred AUR helper.
- **pipx:**

  ```sh
  pipx install hue-theme
  ```

  The GUI also needs system PyGObject (with its Cairo bindings), GTK ≥ 4.10 and libadwaita ≥ 1.4 (Ubuntu 24.04 / Mint 22, Debian 13, Fedora 39, current Arch). Debian 12 ships older GTK/libadwaita; the CLI works there, the GUI does not. Install those with your distribution's package manager, then make system packages available to pipx:

  ```sh
  pipx install --system-site-packages hue-theme
  ```

  For an existing pipx installation, reinstall it with that option.

## Quick start

```sh
# Extract and save a dark theme; the command prints its slug.
hue generate ~/Pictures/wallpaper.jpg --mode dark --name 'Dusk Harbor'
# Inspect terminal swatches and contrast checks.
hue preview dusk-harbor
# Apply to detected, enabled plugins; preview changes first if desired.
hue apply dusk-harbor --dry-run
hue apply dusk-harbor
# Or select plugins explicitly.
hue apply dusk-harbor --only kitty,waybar
# Reapply the previous journalled theme.
hue undo
# Remove hue changes for selected plugins, or for all plugins.
hue restore kitty waybar
hue restore
# Inspect available themes, plugins and detected apps.
hue list themes
hue list plugins
hue list detected
# Check detection, hook health and reloads.
hue doctor
```

`hue generate` also accepts `--mode light`. `hue list` without an argument lists themes. Themes can be referenced by slug, a theme directory, or a `theme.json` path.

| Exit code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | User error |
| 2 | Partial apply: one or more reloads failed |
| 3 | Apply aborted before changes, for example because rendering failed |

## Supported apps

| App | Reload behaviour |
| --- | --- |
| kitty | SIGUSR1; running windows recolour live |
| Alacritty | `live_config_reload` reloads the config; colours set in your own `[colors]` table still win (hue warns) |
| foot | New windows pick up the colours; a `[colors]` section in your `foot.ini` still wins (hue warns) |
| GTK 3 and GTK 4 | Restart apps; libadwaita supports accent and surfaces only, not full restyling |
| Waybar | SIGUSR2 reloads CSS, with restart fallback |
| Sway | `swaymsg reload` |
| Hyprland | `hyprctl reload` |
| mako | `makoctl reload`; needs mako ≥ 1.9 for `include=` (Ubuntu 24.04 / Mint 22 ship 1.8, so hue refuses there) |

## Safety and recovery

hue wraps include hooks in identifiable marker blocks and backs up a target before first touching it. Replace-mode plugins back up and replace the target instead, and carry a visible warning. `hue undo` reapplies the previous journalled theme; `hue restore [plugin…]` removes hue's hooks and outputs and restores replace-mode backups.

The safety invariants are:

1. Outside hue's own config, data and state directories, writes occur only inside marker blocks or in replace mode after a backup.
2. Applying the same theme twice changes nothing.
3. Restoring after any sequence of applies returns the original files.
4. hue never runs as root and never writes outside `$HOME`.

Set `HUE_NO_RELOAD=1` to skip application reloads, for example when inspecting changes or running tests.

## File locations

XDG environment variables override these default locations; configured directories must remain under `$HOME` for writes.

| Purpose | Default location |
| --- | --- |
| Configuration | `~/.config/hue/config.toml` |
| Generated app files | `~/.config/hue/out/` |
| Saved themes | `~/.local/share/hue/themes/<slug>/theme.json` |
| User plugins | `~/.local/share/hue/plugins/` |
| Backups | `~/.local/state/hue/backups/` |
| Apply journal | `~/.local/state/hue/journal.jsonl` |
| Hook state | `~/.local/state/hue/hooks.json` |

See the [plugin-authoring guide](docs/plugin-authoring.md) to add or override an app integration.

## Development

Python 3.11 or newer is required; install the system PyGObject, GTK4 and libadwaita dependencies for GUI development. Create a virtual environment that can see system packages:

```sh
uv venv --python /usr/bin/python3 --system-site-packages .venv
uv pip install -e '.[dev]'
pytest --cov=hue
```

After intentionally changing bundled plugin output, update and review the golden files:

```sh
HUE_UPDATE_GOLDEN=1 pytest tests/test_golden.py
```

The authoritative design and safety requirements are in [SPEC.md](SPEC.md).

## License

GPL-3.0-or-later; see [LICENSE](LICENSE).
