"""Command-line interface for hue."""
from __future__ import annotations

import argparse
import os
import sys

from hue import __version__
from hue.core import apply as apply_core
from hue.core import config, extract, palette, plugins, render


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="hue", description="Generate and apply wallpaper colour themes")
    parser.add_argument("--version", action="version", version=f"hue {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    generate = commands.add_parser("generate", help="generate a theme from an image")
    generate.add_argument("image")
    generate.add_argument("--mode", choices=("dark", "light"), default="dark")
    generate.add_argument("--name")
    generate.add_argument("--vibrancy", choices=("material", "vivid", "muted"), default="material")

    preview = commands.add_parser("preview", help="show theme colours and contrast")
    preview.add_argument("theme")
    apply = commands.add_parser("apply", help="apply a saved theme")
    apply.add_argument("theme")
    apply.add_argument("--only", help="comma-separated plugin ids")
    apply.add_argument("--dry-run", action="store_true")
    commands.add_parser("undo", help="reapply the previous theme")
    restore = commands.add_parser("restore", help="restore original configurations")
    restore.add_argument("plugins", nargs="*")
    listing = commands.add_parser("list", help="list themes or plugins")
    listing.add_argument("kind", nargs="?", choices=("themes", "plugins", "detected"), default="themes")
    doctor = commands.add_parser("doctor", help="inspect plugin health")
    doctor.add_argument("--reload", action="store_true", help="test plugin reload commands")
    return parser


def _results(results: list[apply_core.PluginResult]) -> None:
    for result in results:
        message = f": {result.message}" if result.message else ""
        print(f"{result.id}: {result.status}{message}")


def _preview(theme: palette.Theme) -> None:
    use_color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    for key, value in [(key, theme.colors[key]) for key in palette.COLOR_KEYS] + [
        (f"ansi[{index}]", value) for index, value in enumerate(theme.ansi)
    ]:
        swatch = ""
        if use_color:
            r, g, b = (int(value[i:i + 2], 16) for i in (1, 3, 5))
            swatch = f"\x1b[48;2;{r};{g};{b}m  \x1b[0m "
        print(f"{key:<16} {swatch}{value}")
    print("\nPair                             Ratio  Required  Result")
    for check in palette.contrast_report(theme):
        pair = f"{check.fg} / {check.bg}"
        print(f"{pair:<32} {check.ratio:>5.2f}  {check.required:>8.2f}  {'PASS' if check.ok else 'FAIL'}")


def _list(kind: str) -> None:
    if kind == "themes":
        for slug in palette.list_themes():
            print(slug)
        return
    cfg = config.load_config()
    found = apply_core.configured_plugins(cfg)
    enabled = config.enabled(found, cfg)
    if kind == "detected":
        for plugin in plugins.detected(found).values():
            print(plugin.id)
        return
    print("ID\tTier\tName\tDetected\tEnabled")
    for plugin in found.values():
        detection = "yes" if plugins.is_detected(plugin) else "no"
        active = "yes" if plugin.id in enabled else "no"
        print(f"{plugin.id}\t{plugin.tier}\t{plugin.name}\t{detection}\t{active}")


def _doctor(test_reload: bool) -> None:
    for plugin in apply_core.configured_plugins(config.load_config()).values():
        print(f"{plugin.id}: detected {'yes' if plugins.is_detected(plugin) else 'no'}")
        for target, status in apply_core.hook_status(plugin).items():
            print(f"  {target}: {status}")
        if test_reload:
            ok, message = apply_core.reload_plugin(plugin)
            print(f"  reload: {'ok' if ok else 'failed'}{': ' + message if message else ''}")


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.command == "generate":
            apply_core.ensure_safe()
            theme = extract.extract(args.image, mode=args.mode, name=args.name, vibrancy=args.vibrancy)
            print(palette.save_theme(theme))
        elif args.command == "preview":
            _preview(palette.load_theme(args.theme))
        elif args.command == "apply":
            apply_core.ensure_safe()
            only = [item.strip() for item in args.only.split(",")] if args.only is not None else None
            if only is not None and any(not item for item in only):
                raise ValueError("--only requires comma-separated plugin ids")
            result = apply_core.apply(palette.load_theme(args.theme), only=only, dry_run=args.dry_run)
            if args.dry_run and result.diff:
                print(result.diff, end="" if result.diff.endswith("\n") else "\n")
            _results(result.results)
            return result.exit_code
        elif args.command == "undo":
            apply_core.ensure_safe()
            result = apply_core.undo()
            _results(result.results)
            return result.exit_code
        elif args.command == "restore":
            apply_core.ensure_safe()
            results = apply_core.restore(args.plugins or None)
            _results(results)
            return 2 if any(result.status == "reload_failed" for result in results) else 0
        elif args.command == "list":
            _list(args.kind)
        elif args.command == "doctor":
            if args.reload:
                apply_core.ensure_safe()
            _doctor(args.reload)
        return 0
    except (apply_core.ApplyAborted, render.RenderError) as exc:
        print(f"hue: error: {exc}", file=sys.stderr)
        return 3
    except (palette.ThemeError, ValueError, plugins.PluginError, extract.ExtractError,
            FileNotFoundError, apply_core.NothingToUndo, PermissionError) as exc:
        print(f"hue: error: {exc}", file=sys.stderr)
        return 1
