# Agent instructions

- [SPEC.md](SPEC.md) is authoritative for behaviour and safety.
- `hue/core/` owns extraction, palettes, plugins, rendering and apply/undo; `hue/cli.py` and `hue/gui/` are interfaces and call only `hue.core`. Bundled plugins live in `hue/plugins/<id>/`; tests and fixtures live in `tests/`.
- Preserve safety invariants: outside hue-owned config/data/state directories, write only marked blocks or replace after backup; repeated apply is idempotent; restore returns originals; never run as root or write outside `$HOME`.
- Tests must use the fixture `$HOME` and never reload or signal real processes; inject a runner when testing reloads.
- Gate changes with `.venv/bin/pytest --cov=hue --cov-fail-under=80`.
- When bundled output changes intentionally, update and review golden files with `HUE_UPDATE_GOLDEN=1 pytest tests/test_golden.py`. Every bundled plugin needs a golden render test.
