"""Shared fixtures. Every test runs against an isolated fixture $HOME: nothing touches the
real home directory, and reloads never reach real processes."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("HUE_NO_RELOAD", "1")
    return home


@pytest.fixture
def fake_bin(tmp_path: Path):
    """fake_bin("kitty") puts an executable named kitty on the fixture PATH."""

    def make(name: str) -> Path:
        path = tmp_path / "bin" / name
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return path

    return make


@pytest.fixture
def theme_dict() -> dict:
    return json.loads((FIXTURES / "theme.json").read_text())


@pytest.fixture
def theme(theme_dict):
    from hue.core.palette import Theme

    return Theme.from_dict(theme_dict)
