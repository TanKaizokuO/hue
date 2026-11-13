# hue — Specification

> Status: draft v0.1 · 2026-11-13 · License: GPL-3.0

**hue** turns a wallpaper into a colour theme and *actually applies it* to the apps on any Linux desktop: it detects your configs, hooks in safely, reloads live, and undoes cleanly.

---

## 1. Problem

Wallpaper-to-theme tools already exist, but each stops short:

| Tool | Gap |
|---|---|
| Aether | GUI is good, but outside Omarchy "Apply" only writes files to `~/.config/aether/theme/`. It's AUR-first. |
| pywal16 / wallust / matugen | CLI only. You wire every app by hand, and there's no undo. |
| Gradience | Themes libadwaita only (and the project is archived). |

hue fills the gap: **detect → hook → reload → undo**, on any distro, with a GUI on top.

## 2. Goals and non-goals

**Goals**
- G1. Wallpaper → readable palette (dark or light) in under 2 s for a 4K image.
- G2. One-click apply to every detected, supported app, with live reload where the app supports it.
- G3. Never destroy user config: changes are minimal, reversible and backed up.
- G4. Adding an app means adding a plugin folder, with no core code changes.
- G5. Installable on Mint/Ubuntu/Debian, Arch and Fedora without building from source.

**Non-goals (v1)**
- Full desktop-shell theming (GNOME Shell, Cinnamon, KDE Plasma styles). Accent colours come later.
- Icon or cursor theme generation.
- Hosting a theme marketplace.
- macOS and Windows.

## 3. Users

1. **Tiling-Wayland users** (Hyprland, Sway, niri): heavy customisers, the early adopters.
2. **Any-desktop terminal and GTK users**: want matching terminal, tmux, editor and GTK colours.
3. **Plugin authors**: add support for their favourite app through a PR.

## 4. Core concepts

| Term | Meaning |
|---|---|
| **Palette** | The canonical colour set (§5). The single source of truth. |
| **Theme** | A saved palette plus metadata (name, wallpaper, mode). |
| **Plugin** | A folder describing one app: how to detect it, the template, how to hook it in, how to reload it (§6). |
| **Hook** | The single line hue adds to a user config to include its managed file. |
| **Apply transaction** | An atomic render + hook + reload run, with a recorded undo journal (§7). |

## 5. Palette schema

`~/.local/share/hue/themes/<slug>/theme.json`

```json
{
  "schema": 1,
  "name": "Dusk Harbor",
  "mode": "dark",
  "wallpaper": "/home/u/Pictures/harbor.jpg",
  "colors": {
    "background": "#14161b", "surface": "#1d2027", "surface_alt": "#262a33",
    "foreground": "#e6e8ee", "muted": "#9aa0ad",
    "accent": "#6fa8ff", "accent_fg": "#0b1220",
    "border": "#3a3f4b", "error": "#ff7a7a", "warning": "#f5c56b", "success": "#7fd18b",
    "ansi": ["#1d2027","#ff7a7a","#7fd18b","#f5c56b","#6fa8ff","#c792ea","#6fd6d6","#c9ccd4",
             "#3a3f4b","#ff9a9a","#9fe3a9","#ffd98a","#93bfff","#dbb0f5","#93e6e6","#ffffff"]
  }
}
```

**Extraction rules**
- Use Material Color Utilities (`materialyoucolor`) for the seed and tonal palettes. Pillow k-means is the fallback.
- **Contrast floor:** `foreground` against `background`, `surface` and `surface_alt` must reach ≥ 4.5:1, and `muted` ≥ 3:1. Adjust lightness, never hue, until each pair passes.
- ANSI 1–6 keep their semantic hues (red, green, yellow, blue, magenta, cyan), tinted toward the seed, each ≥ 3:1 against `background`.
- Output is deterministic: the same image and settings give the same palette.

## 6. Plugin format

```
plugins/kitty/
  manifest.toml
  template.j2
  preview.svg        # optional, for the GUI preview
```

```toml
id = "kitty"
name = "kitty"
tier = 1                          # 1 any desktop · 2 tiling wayland · 3 desktop accents

[detect]
binaries = ["kitty"]
configs  = ["$XDG_CONFIG_HOME/kitty/kitty.conf"]

[output]
path = "$XDG_CONFIG_HOME/hue/out/kitty.conf"     # managed file, always overwritten

[hook]
target = "$XDG_CONFIG_HOME/kitty/kitty.conf"
line   = "include {output}"       # added once, inside hue markers
position = "end"                  # end | start
create_if_missing = true

[reload]
strategy = "signal"               # signal | command | restart | none
command  = "pkill -USR1 -x kitty"
note     = "Running windows recolour immediately."
```

- Templates are Jinja2 with filters `hex`, `rgb`, `rgba(alpha)`, `strip_hash`, `lighten(n)`, `darken(n)`.
- Hook lines are wrapped in markers so hue can always find and remove them:
  ```
  # >>> hue >>>
  include ~/.config/hue/out/kitty.conf
  # <<< hue <<<
  ```
- Apps with no include mechanism use `hook.mode = "replace"`. hue then backs up the original file and symlinks it. This is allowed only with a visible warning in the UI.
- **Reload pitfall, waybar:** `SIGUSR2` reloads CSS but does not reliably apply config or module changes. hue only touches waybar's CSS, so `signal` is the default, with `restart` (`pkill -x waybar; swaymsg exec waybar` / `hyprctl dispatch exec waybar`) as the fallback.

**v0.1 plugin set:** kitty, alacritty, foot, gtk (3+4), waybar, sway, hyprland, mako.

## 7. Apply and undo

**Apply(theme, plugins):**
1. Resolve plugins: detected ∩ enabled.
2. Render every template to a temp dir. If any render fails, abort with nothing written.
3. **Backup:** the first time hue touches a target, copy it to `~/.local/state/hue/backups/<plugin>/<timestamp>/`.
4. Move rendered files atomically into `~/.config/hue/out/` (write to temp, then `rename`).
5. Insert hook lines that aren't already present (idempotent).
6. Run reloads in parallel with a 5 s timeout each. A failed reload is a warning, not a rollback.
7. Write a journal entry to `~/.local/state/hue/journal.jsonl`: theme, plugins, files touched, hooks added.

**Undo (`hue undo`)** re-applies the previous journal entry's theme.
**Restore (`hue restore [plugin…]`)** removes hue's hook markers and outputs, restores `replace`-mode backups and reloads. The result must be byte-identical to the pre-hue state for `include`-mode plugins.

**Safety invariants**
- I1. hue writes outside `~/.config/hue/`, `~/.local/share/hue/` and `~/.local/state/hue/` only inside marker blocks, or in `replace` mode after a backup.
- I2. Applying the same theme twice changes nothing.
- I3. `restore` after any sequence of applies gives the original files back.
- I4. hue never runs as root and never writes outside `$HOME`.

## 8. Interfaces

### CLI
```
hue generate <image> [--mode dark|light] [--name N]   # → saves theme, prints slug
hue preview  <theme>                                   # terminal swatches + contrast report
hue apply    <theme> [--only kitty,waybar] [--dry-run] # --dry-run prints a diff
hue undo
hue restore  [plugin…]
hue list     [themes|plugins|detected]
hue doctor                                             # detection, hook health, reload test
```
Exit codes: 0 ok · 1 user error · 2 partial apply (some reloads failed) · 3 aborted, nothing changed.

### GUI (GTK4 + libadwaita)
- **Home:** wallpaper grid from `~/Pictures` and configured folders, plus drag-and-drop.
- **Editor:** swatch row (click → `Gtk.ColorDialog`), dark/light toggle, "regenerate from seed", contrast badges on each pair.
- **Preview:** mock terminal, bar, window border and GTK widgets, re-rendered live.
- **Apply sheet:** detected apps with checkboxes, then Apply. Shows per-app results and an **Undo** toast.
- **Settings:** plugin enable/disable, wallpaper folders, "Restore my original look".
- The GUI only calls `hue.core`. Nothing in the GUI is unavailable from the CLI.

## 9. Architecture

```
hue/
  core/
    extract.py    image → Palette
    palette.py    schema, validation, contrast fixes
    plugins.py    discover, load manifests, detect
    render.py     Jinja env + filters
    apply.py      transaction, hooks, backups, journal, reload
  cli.py          argparse/typer entry point
  gui/            libadwaita app (Adw.Application)
plugins/          bundled; users add more in ~/.local/share/hue/plugins/
tests/
```

- Python ≥ 3.11 and PyGObject. Dependencies: `jinja2`, `pillow`, `materialyoucolor`, `tomli` (on 3.10 only).
- Paths follow XDG strictly. Config lives in `~/.config/hue/config.toml`.
- Development: a `.venv` in the repo with `--system-site-packages` (for PyGObject).

## 10. Distribution

| Channel | Priority |
|---|---|
| `.deb` (Mint/Ubuntu/Debian), built in CI | v0.1 |
| AUR `hue-theme` / `hue-theme-git` | v0.1 |
| pipx (CLI; GUI if system PyGObject is present) | v0.1 |
| Fedora COPR | v0.2 |
| Flatpak | Deferred: the sandbox blocks `~/.config` writes and host reloads (would need `flatpak-spawn --host`) |

## 11. MVP (v0.1) acceptance criteria

- [ ] `hue generate` on 20 sample wallpapers: every palette passes the §5 contrast floor.
- [ ] On a fresh Sway + kitty + waybar + mako + GTK setup, `hue apply` recolours all of them without a logout.
- [ ] Same on Hyprland.
- [ ] `hue restore` leaves every touched file byte-identical to the original (tested with a fixture `$HOME`).
- [ ] Applying the same theme twice produces an empty diff.
- [ ] The GUI completes wallpaper → edit → apply → undo without errors.
- [ ] Installs from the `.deb` on Linux Mint 22 and from the AUR.
- [ ] The README has a demo GIF and a plugin-authoring guide.
- [ ] Core test coverage ≥ 80%; every plugin has a golden-file render test.

## 12. Roadmap

- **v0.2:** tmux, btop, yazi, starship, VS Code (a generated local theme extension, plus Open VSX compatibility), rofi, swaync, niri, `hue doctor`, COPR.
- **v0.3:** community plugin index, theme import/export (including Aether and pywal formats), a wallpaper-change trigger.
- **v0.4:** desktop accent colours: KDE, Cinnamon, GNOME `accent-color`.

## 13. Risks and open questions

| Risk / question | Mitigation / decision needed |
|---|---|
| Name clash: "hue" is widely used (Philips Hue CLIs, PyPI) | Check PyPI, Debian and AUR availability. The package may need to be `hue-theme` with the binary still `hue`. |
| Apps without an include mechanism | `replace` mode plus backup plus warning, and a per-plugin `hook.mode` field. |
| libadwaita ignores most custom CSS | Document it as "accent + surfaces only". Don't promise full GTK4 restyling. |
| Reload signals differ by version (waybar example in §6) | Per-plugin `strategy` with a fallback, and `hue doctor` to test it. |
| Material palettes look washed out for some images | Offer extraction "vibrancy" presets (Material / Vivid / Muted). |
| Overlap with Aether | Position as the apply layer; offer Aether theme import; credit it in the README. |

## 14. Prior art

- Aether — https://github.com/bjarneo/aether
- pywal16, wallust, matugen (palette generators with templates)
- Gradience (libadwaita themer, archived)
