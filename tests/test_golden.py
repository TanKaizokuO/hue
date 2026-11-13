"""Golden renders for every bundled plugin."""

import os
from pathlib import Path

import pytest

from hue.core.paths import bundled_plugins_dir
from hue.core.plugins import load_plugin
from hue.core.render import render


PLUGIN_DIRS = sorted(path for path in bundled_plugins_dir().iterdir() if path.is_dir())
GOLDEN_DIR = Path(__file__).parent / "golden"


@pytest.mark.parametrize("plugin_dir", PLUGIN_DIRS, ids=lambda path: path.name)
def test_bundled_plugin_golden(plugin_dir, theme):
    plugin = load_plugin(plugin_dir)
    assert plugin.hooks, f"{plugin.id} must define at least one hook"
    actual = render(plugin, theme)
    golden = GOLDEN_DIR / f"{plugin.id}.out"
    if os.environ.get("HUE_UPDATE_GOLDEN") == "1":
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(actual, encoding="utf-8")
        return
    assert golden.is_file(), f"Missing {golden}; run with HUE_UPDATE_GOLDEN=1 to generate golden files"
    assert actual == golden.read_text(encoding="utf-8")
